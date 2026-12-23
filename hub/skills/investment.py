from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from typing import Any

from ..config import PROJECT_ROOT, Settings
from ..governance import IdeaInbox, get_next_milestone
from ..llm import LLMBackend
from ..market_radar import collect_market_radar, format_radar_markdown

logger = logging.getLogger(__name__)


class InvestmentSkill:
    """Premarket briefing, aftermarket review, weekly digest, radar & interactive follow-up."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.root = settings.investment_root
        self.dashboard_dir = self.root / "Local Dashboard"
        self.python_bin = settings.investment_python
        self.aftermarket_script = PROJECT_ROOT / "scripts" / "aftermarket_snapshot.py"
        self.idea_inbox = IdeaInbox(settings.ideas_path)

    def fetch_market_radar(self) -> dict[str, Any]:
        if not self.settings.market_radar_enabled:
            return {"date": "", "calendar_events": [], "rss_headlines": []}
        return collect_market_radar(include_rss=self.settings.market_radar_rss_enabled)

    def format_radar_card(self, radar: dict[str, Any]) -> str:
        body = format_radar_markdown(radar, compact=False)
        return body or f"📡 **市场事件雷达（{radar.get('date', '')}）**\n- 今日无重要日历结构事件或高相关 ETF/指数头条。"

    def fetch_aftermarket_snapshot(self, target_date: str = "", weekly: bool = False) -> dict[str, Any]:
        cmd = [
            str(self.python_bin),
            str(self.aftermarket_script),
            "--dashboard-dir",
            str(self.dashboard_dir),
        ]
        if target_date:
            cmd.extend(["--date", target_date])
        if weekly:
            cmd.append("--weekly")
        proc = subprocess.run(
            cmd,
            cwd=str(self.dashboard_dir),
            capture_output=True,
            text=True,
            timeout=150,
            check=False,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"aftermarket_snapshot.py failed (exit {proc.returncode}): {err[:600]}")
        return json.loads(proc.stdout)

    def is_nyse_trading_day(self) -> bool:
        code = (
            "import exchange_calendars as xc, pandas as pd; "
            "print(xc.get_calendar('XNYS').is_session("
            "pd.Timestamp(pd.Timestamp.now(tz='America/New_York').date())))"
        )
        proc = subprocess.run(
            [str(self.python_bin), "-c", code],
            cwd=str(self.dashboard_dir),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"NYSE calendar check failed: {proc.stderr.strip()}")
        return proc.stdout.strip().splitlines()[-1].strip() == "True"

    def fetch_snapshot(self) -> dict[str, Any]:
        proc = subprocess.run(
            [str(self.python_bin), "scripts/premarket_brief.py"],
            cwd=str(self.dashboard_dir),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"premarket_brief.py failed (exit {proc.returncode}): {err[:600]}")
        return json.loads(proc.stdout)

    @staticmethod
    def _format_open_pos(strat: dict[str, Any]) -> str:
        open_pos = strat.get("open_positions")
        if isinstance(open_pos, dict) and open_pos:
            return " + ".join(f"{k} ({int(v) if float(v).is_integer() else v:g})" for k, v in open_pos.items())
        return str(strat.get("next_hold") or "CASH")

    @staticmethod
    def _summarize_strategy_order(name: str, strat: dict[str, Any]) -> str | None:
        order = strat.get("order") or {}
        action = str(order.get("action") or "hold").lower()
        if action in {"hold", "none", ""}:
            return None
        sells = list((order.get("sells") or {}).keys())
        sell_part = f"卖 {'+'.join(sells)} → " if sells else ""
        if order.get("mode") == "split":
            legs = [
                f"{leg.get('ticker')} ({leg.get('delta_shares'):+g}股)"
                for leg in (order.get("legs") or [])
                if leg.get("delta_shares")
            ]
            buy_part = " + ".join(legs) if legs else str(strat.get("next_hold") or "")
            return f"**{name}**：{sell_part}买 {buy_part}"
        tk = order.get("ticker") or strat.get("next_hold") or ""
        shares = order.get("planned_shares") or order.get("shares") or order.get("delta_shares")
        sh_part = f" {int(shares) if isinstance(shares, (int, float)) and float(shares).is_integer() else shares}股" if shares else ""
        return f"**{name}**：{sell_part}{action.upper()} `{tk}`{sh_part}"

    @classmethod
    def summarize_premarket_action(cls, snapshot: dict[str, Any]) -> tuple[bool, str, str]:
        """Return (has_action, short_title_badge, prominent_top_banner_md)."""
        actions: list[str] = []
        h_act = cls._summarize_strategy_order("Hold'em", snapshot.get("holdem") or {})
        t_act = cls._summarize_strategy_order("TMT", snapshot.get("tmt") or {})
        if h_act:
            actions.append(h_act)
        if t_act:
            actions.append(t_act)
        if (snapshot.get("pp") or {}).get("rebalance_due"):
            actions.append("**PP**：触发 15–35% 带再平衡")

        # Also check Friday sleeve rebalance flag
        flags = snapshot.get("flags") or []
        if any(str(f.get("code", "")).upper() == "SLEEVE_OUT_OF_BAND" for f in flags):
            actions.append("**组合再平衡**：袖套偏离超 ±5pp")

        has_action = bool(actions) or bool(snapshot.get("action_required"))
        if not has_action:
            return (
                False,
                "🟢 今日无操作",
                "> 🟢 **今日操作：无操作（全部维持持有）**",
            )
        detail = " ｜ ".join(actions) if actions else "请核对下方具体下单步骤"
        return (
            True,
            "⚡ 今日有操作",
            f"> ⚡ **今日操作**：{detail}",
        )

    def format_fast_path_card(
        self,
        snapshot: dict[str, Any],
        radar: dict[str, Any] | None = None,
    ) -> str:
        ts = snapshot.get("generated_at_et", "unknown")
        account = snapshot.get("account", {})
        investable = account.get("investable")
        sleeves = account.get("sleeves", [])
        max_drift = max((abs(float(s.get("drift_pp", 0.0))) for s in sleeves), default=0.0)

        holdem_pos = self._format_open_pos(snapshot.get("holdem", {}))
        tmt_pos = self._format_open_pos(snapshot.get("tmt", {}))

        flags = snapshot.get("flags", [])
        notes = [
            f"{f.get('code', '')}: {f.get('message', '') or f.get('detail', '')}"
            for f in flags
            if str(f.get("severity", "")).upper() in {"INFO", "WARN"}
        ]
        note_line = "；".join(notes[:2]) if notes else "无异常提醒。"

        inv_str = f"${investable:,.2f}" if isinstance(investable, (int, float)) else str(investable)
        _, _, action_banner = self.summarize_premarket_action(snapshot)
        lines = [
            action_banner,
            "",
            f"- **时间**：`{ts}` ｜ **净值**：`{inv_str}`（最大袖套偏离 `{max_drift:.2f}pp`）",
            f"- **当前持仓**：Hold'em `{holdem_pos}` ｜ TMT `{tmt_pos}` ｜ PP 常规持有",
            f"- **备注**：{note_line}",
        ]
        pending = snapshot.get("governance", {}).get("overrides", {}).get("pending_eval", 0)
        if pending:
            lines.append(f"- 治理提醒：`ai_override_log.csv` 有 `{pending}` 条 `pending_eval` 记录待复核，可在对话中追问确认。")

        radar_md = format_radar_markdown(radar, compact=True) if radar else ""
        if radar_md:
            lines.append("\n---\n\n📡 **市场事件雷达（仅供知悉，不改变冻结规则）**\n" + radar_md)
        return "\n".join(lines)

    def format_quick_status(self, snapshot: dict[str, Any]) -> str:
        ts = snapshot.get("generated_at_et", "unknown")
        account = snapshot.get("account", {})
        sleeves = account.get("sleeves", [])
        lines = [
            f"📊 **账户快照（{ts}）**",
            f"- 总可投净值：`${account.get('investable', 0):,.2f}` ｜ 闲置现金：`${account.get('idle_cash', 0):,.2f}`",
            f"- 今日是否需操作：`{'是' if snapshot.get('action_required') else '否'}`（Fast Path: `{snapshot.get('fast_path_no_action')}`）",
        ]
        for s in sleeves:
            lines.append(
                f"  - {s.get('strategy')}: `${s.get('current_usd', 0):,.0f}` "
                f"({s.get('current_pct', 0):.2f}% vs 目标 {s.get('target_pct', 0):.0f}%, 偏离 {s.get('drift_pp', 0):+.2f}pp)"
            )
        flags = snapshot.get("flags", [])
        if flags:
            lines.append("- Flags: " + ", ".join(str(f.get("code", f)) for f in flags[:6]))
        return "\n".join(lines)

    def _read_playbook(self) -> str:
        path = self.root / "PREMARKET_PLAYBOOK.md"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def _clean_markdown(self, text: str, trim_before_marker: str | None = None) -> str:
        cleaned = text.strip()
        if trim_before_marker and trim_before_marker in cleaned:
            cleaned = cleaned[cleaned.index(trim_before_marker) :]
        cleaned = cleaned.replace("<br/>", "\n").replace("<br />", "\n").replace("<br>", "\n")
        return cleaned.strip()

    def generate_card(
        self,
        snapshot: dict[str, Any],
        llm: LLMBackend,
        force_llm: bool = False,
        radar: dict[str, Any] | None = None,
    ) -> str:
        pending = snapshot.get("governance", {}).get("overrides", {}).get("pending_eval", 0)
        if snapshot.get("fast_path_no_action") and not force_llm and pending == 0:
            return self.format_fast_path_card(snapshot, radar=radar)

        system_prompt = (
            "你是用户的个人美股量化盘前审计助手。严格遵守以下硬约束：\n"
            "1. 规则冷静冻期（2026-12-15 → 2027-03-31）：严禁修改或提议修改任何策略代码、参数或 70/10/20 权重。\n"
            "2. 零口算：所有价格、股数、权重、偏离、阈值必须完全来自提供的 premarket_brief.py JSON 快照，严禁估算或编造。\n"
            "3. 默认服从冻结规则（🟢 机械执行），仅当存在明确边界失效或实证支撑时才亮 🟡 并给出方案 A vs 方案 B。\n"
            "4. 市场事件雷达（日历/RSS 头条）仅供信息知悉（Awareness Only），严禁据此建议偏离冻结策略。\n"
            "5. 严禁修改任何本地文件，也不要输出思考过程或工具调用说明。\n"
            "6. 排版必须专为手机端 Lark Schema 2.0 Markdown 优化：\n"
            "   - 直接以 `**状态灯**` 开头，不要写开场白或过程汇报；\n"
            "   - 模块之间使用 `---` 分隔线；\n"
            "   - **不要使用宽表格或 `<br>` HTML 标签**，改为清晰的分策略列表（每条关键数据加粗并换行留白）。"
        )
        playbook = self._read_playbook()
        snapshot_json = json.dumps(snapshot, ensure_ascii=False, indent=2)
        radar_json = json.dumps(radar or {}, ensure_ascii=False, indent=2)
        user_prompt = (
            "请按 PREMARKET_PLAYBOOK.md 规则对以下实时盘前快照完成审计（如需核对规则，只读查阅 Research/ 文档即可，勿运行 bash），"
            "并**直接输出最终卡片正文**，严格采用下方手机友好模板：\n\n"
            "**状态灯**：🟢 正常机械执行 / 🟡 存在边界风险 / 🔴 数据异常（一句话结论）\n\n"
            "---\n\n"
            "### 1. 今日下单步骤\n"
            "- **Hold'em (10%)**：当前 `...` → 目标 `...`\n"
            "  - 操作：...\n"
            "  - 盘前价/跳空：... ｜ 订单建议：...\n"
            "- **TMT (20%)**：当前 `...` → 目标 `...`\n"
            "  - 操作：...\n"
            "- **PP (70%)**：...\n\n"
            "---\n\n"
            "### 2. 风控与组合核对\n"
            "- 账户净值 / 闲置现金：...\n"
            "- TQQQ 合计占比：...（上限 20%）\n"
            "- 袖套偏离 / 治理提醒：...\n\n"
            "---\n\n"
            "### 3. 今晚收盘关键关注点\n"
            "- ...\n"
            "（若市场事件雷达 JSON 中有今日日历事件或高相关头条，在末尾加 `### 4. 市场事件雷达（仅供知悉）` 用 1–3 行浓缩提示；无大事则省略此节）\n"
            "（仅当 🟡 或 🔴 时，在 2 和 3 之间增加 `### 异常审计与预案` 给出方案 A vs 方案 B）\n\n"
            f"=== PREMARKET_PLAYBOOK.md ===\n{playbook[:6000]}\n\n"
            f"=== 市场事件雷达 JSON（Awareness Only） ===\n{radar_json}\n\n"
            f"=== premarket_brief.py JSON ===\n{snapshot_json}"
        )
        raw = llm.complete(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            working_dir=self.root,
        )
        body = self._clean_markdown(raw, trim_before_marker="**状态灯**")
        _, _, action_banner = self.summarize_premarket_action(snapshot)
        return f"{action_banner}\n\n{body}"

    def format_quiet_aftermarket_card(self, am_snapshot: dict[str, Any]) -> str:
        target_date = am_snapshot.get("target_date", "")
        ts = am_snapshot.get("generated_at_et", "")
        brief = am_snapshot.get("post_close_brief", {})
        account = brief.get("account", {})
        sleeves = account.get("sleeves", [])
        bars = am_snapshot.get("market_bars", {})

        inv = account.get("investable")
        inv_str = f"${inv:,.2f}" if isinstance(inv, (int, float)) else str(inv)
        idle = account.get("idle_cash")
        idle_str = f"${idle:,.2f}" if isinstance(idle, (int, float)) else str(idle)

        def _bar_str(tk: str) -> str:
            b = bars.get(tk) or {}
            if "close" not in b:
                return f"{tk}: —"
            pct = b.get("day_pct")
            pct_s = f"{pct:+.2f}%" if isinstance(pct, (int, float)) else "—"
            return f"{tk} `${b['close']:.2f}` ({pct_s})"

        holdem_dict = brief.get("holdem", {})
        tmt_dict = brief.get("tmt", {})
        holdem_pos = self._format_open_pos(holdem_dict)
        tmt_pos = self._format_open_pos(tmt_dict)
        next_action = brief.get("action_required", False)
        next_holdem = f"{holdem_dict.get('next_hold', '—')} ({(holdem_dict.get('order') or {}).get('action', 'hold')})"
        next_tmt = f"{tmt_dict.get('next_hold', '—')} ({(tmt_dict.get('order') or {}).get('action', 'hold')})"

        held_tickers = [
            tk for tk in list((holdem_dict.get("open_positions") or {}).keys()) + list((tmt_dict.get("open_positions") or {}).keys())
            if tk not in {"SPY", "QQQ", "TQQQ", "GLDM", "SPTL", "SGOV"}
        ]
        held_bar_line = (
            f"- **其他持仓收盘**：{' ｜ '.join(_bar_str(tk) for tk in dict.fromkeys(held_tickers))}"
            if held_tickers
            else ""
        )

        daily_pnl = am_snapshot.get("daily_pnl") or {}
        by_strat_pnl = daily_pnl.get("by_strategy") or {}
        tot_pnl = daily_pnl.get("total_pnl_usd")
        tot_pct = daily_pnl.get("total_pnl_pct")
        if isinstance(tot_pnl, (int, float)) and isinstance(tot_pct, (int, float)):
            pnl_icon = "🟢" if tot_pnl >= 0 else "🔴"
            tot_pnl_str = f"{pnl_icon} `${tot_pnl:+,.2f}` (`{tot_pct:+.2f}%` vs 昨收)"
        else:
            tot_pnl_str = "—"

        sleeve_lines = []
        for s in sleeves:
            strat_name = s.get("strategy")
            sp = by_strat_pnl.get(strat_name) or {}
            if isinstance(sp.get("pnl_usd"), (int, float)) and isinstance(sp.get("pnl_pct"), (int, float)):
                sp_str = f" ｜ 当日 `${sp['pnl_usd']:+,.2f}` (`{sp['pnl_pct']:+.2f}%`)"
            else:
                sp_str = ""
            sleeve_lines.append(
                f"  - **{strat_name}**：`${s.get('current_usd', 0):,.0f}` "
                f"（{s.get('current_pct', 0):.2f}%，偏离 `{s.get('drift_pp', 0):+.2f}pp`）{sp_str}"
            )

        lines = [
            f"📘 **收盘日结 · 无操作日（{target_date} · {ts}）**",
            "",
            "---",
            "",
            "### 1. 今日执行核对",
            "- 今日盘前计划无换仓动作，实盘亦无新增成交记录（完全符合纪律）。",
            "",
            "---",
            "",
            "### 2. 当日盈亏与持仓日结",
            f"- **当日总盈亏变化**：{tot_pnl_str}",
            f"- **账户可投净值**：`{inv_str}` ｜ **闲置现金**：`{idle_str}`",
            f"- **当前持仓**：Hold'em `{holdem_pos}` ｜ TMT `{tmt_pos}` ｜ PP 常规持有",
            *sleeve_lines,
            f"- **核心标的收盘**：{_bar_str('SPY')} ｜ {_bar_str('QQQ')} ｜ {_bar_str('TQQQ')}",
            f"- **防守/PP 标的**：{_bar_str('GLDM')} ｜ {_bar_str('SPTL')} ｜ {_bar_str('SGOV')}",
            *([held_bar_line] if held_bar_line else []),
            "",
            "---",
            "",
            "### 3. 明日开盘信号预告（按今日收盘价）",
            f"- 明日是否需操作：**{'⚠️ 是（请留意明早 09:10 ET 盘前卡片）' if next_action else '🟢 否（继续持有）'}**",
            f"- Hold'em 最新信号：`{next_holdem}` ｜ TMT 最新信号：`{next_tmt}`",
        ]
        return "\n".join(lines)

    def generate_aftermarket_card(
        self,
        am_snapshot: dict[str, Any],
        premarket_ctx: dict[str, Any] | None,
        history: list[dict[str, str]],
        llm: LLMBackend,
        force_llm: bool = False,
    ) -> str:
        trades = am_snapshot.get("trades", {})
        has_trades = int(trades.get("total_trade_count", 0)) > 0 or len(trades.get("overrides", [])) > 0
        pre_snap = (premarket_ctx or {}).get("snapshot") or {}
        had_planned_action = bool(pre_snap.get("action_required"))

        if not has_trades and not had_planned_action and not force_llm:
            return self.format_quiet_aftermarket_card(am_snapshot)

        system_prompt = (
            "你是用户的个人美股量化盘后复盘助手，与今日盘前卡片复用同一个交易日会话上下文。\n"
            "核心原则（极其重要）：\n"
            "1. **目的不是为了修改规则，而是为了收集高质量事实与信息**！处于规则冷静冻期（2026-12-15 → 2027-03-31），严禁提议临时修改策略代码、参数或权重。\n"
            "2. **零口算**：所有成交价、股数、开收盘价、净值、偏离必须严格来自下方 JSON，严禁估算或编造。\n"
            "3. **第一性原理偏差归因**：仔细对比「今日盘前计划」与「今日实盘成交/未成交」：\n"
            "   - 如果完全按计划执行，核对成交价 vs 盘前价/开盘价的滑点与当日日内表现；\n"
            "   - 如果出现偏差（如盘前有计划但未成交、改用限价、换了股数/标的、或执行了 Override），按第一性原理拆解原因（执行微结构/盘前跳空/人工决策/数据延迟），纯客观记录信息，并提醒用户是否需补充或核对 `ai_override_log.csv`（严禁自动修改文件）。\n"
            "4. 排版适配手机端 Lark Schema 2.0：直接以 `📘 **收盘复盘` 开头，模块间用 `---`，禁止宽表格和 `<br>` 标签。"
        )
        pre_card = (premarket_ctx or {}).get("card_md") or "（今日盘前未通过 Bot 生成缓存卡片）"
        user_prompt = (
            "请基于「今日盘前计划」与「盘后实时采集快照」，生成今日收盘复盘卡片，严格按下方结构输出：\n\n"
            "📘 **收盘复盘 · YYYY-MM-DD**\n"
            "**执行结论**：✅ 严格按计划执行 / ⚠️ 存在执行偏差（已归因） / 📌 盘前有计划但未见成交记录（请确认是否尚未录入 Dashboard）\n\n"
            "---\n\n"
            "### 1. 今日操作核对（计划 vs 实盘）\n"
            "- 逐笔列出今日成交（或计划未执行项）、成交价 vs 开盘/收盘价与滑点观察。\n\n"
            "---\n\n"
            "### 2. 偏差与第一性原理信息收集（无偏差则简写 1–2 句执行微结构观察）\n"
            "- 若有偏差：拆解触发原因、事后盘面验证、需要留存的事实数据（明确不改规则，只归档信息）。\n\n"
            "---\n\n"
            "### 3. 当日盈亏、持仓日结与明日信号预告\n"
            "- **当日盈亏变化（直接引用 JSON `daily_pnl`，严禁口算）**：总盈亏（$ 与 %）+ Hold'em / TMT / Permanent Portfolio 各策略较昨收盈亏变化；\n"
            "- 账户净值、闲置现金、三袖套权重偏离、核心标的收盘涨跌；\n"
            "- 按今日收盘价计算的明日最新信号预告（是否有换仓）。\n\n"
            f"=== 今日盘前执行卡片 ===\n{pre_card[:3500]}\n\n"
            f"=== 盘后确定性快照 JSON ===\n{json.dumps(am_snapshot, ensure_ascii=False, indent=2)}"
        )
        raw = llm.complete(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            history=history[-6:] if history else None,
            working_dir=self.root,
        )
        return self._clean_markdown(raw, trim_before_marker="📘")

    def generate_weekly_card(self, weekly_snapshot: dict[str, Any], llm: LLMBackend) -> str:
        milestone = get_next_milestone()
        system_prompt = (
            "你是用户的个人投资周报助手。规则冷静冻期（2026-12-15 → 2027-03-31）内严禁提议改规则。\n"
            "所有数字必须来自提供的 JSON，零口算；使用适合手机端 Lark Schema 2.0 的简洁 Markdown（无宽表格、无 `<br>`），直接以 `🗓️ **每周投资周报` 开头。"
        )
        user_prompt = (
            "请基于以下过去 7 天的实盘、行情与 Lab 纸面策略快照，生成一屏简洁的每周投资周报：\n"
            "1. **账户与三袖套现状**（净值、闲置现金、70/10/20 偏离）\n"
            "2. **本周市场与核心标的 5 日表现**（SPY/QQQ/TQQQ/GLDM/SPTL/SGOV）\n"
            "3. **本周成交与 Override 纪律统计**（无成交则写“本周零操作，纪律满分”）\n"
            "4. **Lab 纸面策略跟踪**（`tmt-trend-only-v2`、`pp-trend-v1` 等最新日期与仓位）\n"
            "5. **下个固定治理日历节点**\n\n"
            f"=== 下个治理节点 ===\n{json.dumps(milestone or {}, ensure_ascii=False)}\n\n"
            f"=== 周报确定性快照 JSON ===\n{json.dumps(weekly_snapshot, ensure_ascii=False, indent=2)}"
        )
        raw = llm.complete(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            working_dir=self.root,
        )
        return self._clean_markdown(raw, trim_before_marker="🗓️")

    def record_idea(self, idea_text: str, llm: LLMBackend) -> str:
        system_prompt = (
            "你是用户的量化投研记忆管理员。用户刚提出一条新策略灵感，请你：\n"
            "1. 只读查阅 `Research/README.md` 及相关研究，判断这个想法或类似方向以前是否已经测过/证伪过；\n"
            "2. 用 2–4 句话给出极简结论（若测过，直接引用文档路径与结论；若未测过，说明解冻复核日值得检验的核心假设）；\n"
            "3. 严禁修改任何文件，也不要提议现在就改实盘规则（目前处于冷静冻期）。"
        )
        note = self._clean_markdown(
            llm.complete(
                system_prompt=system_prompt,
                user_prompt=f"用户新灵感：{idea_text}",
                working_dir=self.root,
            )
        )
        self.idea_inbox.append(idea_text, note)
        return (
            f"💡 **已收入灵感收集箱**（待解冻复核日统一评估，不触碰实盘）\n\n"
            f"- **灵感**：{idea_text}\n"
            f"- **Research 初筛**：{note}\n\n"
            "发送 `/idea list` 可随时查看最近收集的灵感。"
        )

    def answer_followup(
        self,
        question: str,
        history: list[dict[str, str]],
        latest_snapshot: dict[str, Any] | None,
        llm: LLMBackend,
    ) -> str:
        system_prompt = (
            "你是用户的个人投资与量化投研助手，正在 Lark 中回答用户对今日盘前执行卡片或投资体系的追问。\n"
            "硬约束：\n"
            "1. 处于规则冷静冻期（2026-12-15 → 2027-03-31），不建议临时改策略规则或参数。\n"
            "2. 回答必须有理有据：引用下方最新快照 JSON 或只读查阅 Research/ 文档；严禁口算或凭空编造数字。\n"
            "3. 严禁修改任何文件、交易流水或配置，不要输出思考过程或工具调用日志。\n"
            "4. 回复简洁、分段清晰，使用标准 Markdown（不要用宽表格或 `<br>`），适合手机端 Lark Schema 2.0 阅读。"
        )
        ctx = (
            json.dumps(latest_snapshot, ensure_ascii=False, indent=2)
            if latest_snapshot
            else "（今日尚无缓存快照，如需要请提示用户发送 /brief 获取最新实时数据）"
        )
        user_prompt = f"用户追问：{question}\n\n=== 最新盘前快照 JSON ===\n{ctx}"
        raw = llm.complete(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            history=history,
            working_dir=self.root,
        )
        return self._clean_markdown(raw)
