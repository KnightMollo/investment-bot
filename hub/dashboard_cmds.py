from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import PROJECT_ROOT, Settings
from .store import HubStore

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PENDING_TTL_SEC = 600
NY_TZ = ZoneInfo("America/New_York")


class DashboardCommander:
    """Zero-LLM deterministic Dashboard query, trade entry, and svc controller."""

    def __init__(self, settings: Settings, store: HubStore) -> None:
        self.settings = settings
        self.store = store
        self.dashboard_dir = settings.investment_root / "Local Dashboard"
        self.python_bin = settings.investment_python
        self.ops_script = PROJECT_ROOT / "scripts" / "dashboard_ops.py"
        self.svc_script = PROJECT_ROOT / "scripts" / "svc.sh"
        self.backup_dir = PROJECT_ROOT / "data" / "backups"

    def is_owner(self, chat_id: str) -> bool:
        allowed = self.settings.lark_default_chat_id.strip()
        return bool(allowed and chat_id == allowed)

    def _run_ops(self, sub_args: list[str], apply: bool = False) -> dict[str, Any]:
        cmd = [
            str(self.python_bin),
            str(self.ops_script),
            "--dashboard-dir",
            str(self.dashboard_dir),
            "--backup-dir",
            str(self.backup_dir),
        ]
        if apply:
            cmd.append("--apply")
        cmd.extend(sub_args)
        proc = subprocess.run(
            cmd,
            cwd=str(self.dashboard_dir),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        raw = (proc.stdout or "").strip()
        if raw:
            try:
                data = json.loads(raw)
                if not data.get("ok"):
                    raise ValueError(data.get("error") or "dashboard_ops failed")
                return data
            except json.JSONDecodeError:
                pass
        err = (proc.stderr or raw or "unknown error").strip()
        raise RuntimeError(f"dashboard_ops failed (exit {proc.returncode}): {err[:400]}")

    # --- Read-only formatters (zero LLM) ---

    def format_holdem_card(self, snapshot: dict[str, Any]) -> str:
        h = snapshot.get("holdem", {})
        ind = h.get("indicators", {})
        order = h.get("order") or {}
        open_pos = h.get("open_positions") or {}
        pos_str = " + ".join(f"{k} ({v:g})" for k, v in open_pos.items()) or "CASH"
        lines = [
            f"🃏 **Hold'em 实时状态（信号日 {h.get('signal_date', '—')}）**",
            f"- **市场状态**：`{'牛市' if h.get('is_bull') else '熊市'}` ｜ **当前持仓**：`{pos_str}`",
            f"- **目标持仓**：`{h.get('next_hold', '—')}` ｜ **动作**：`{order.get('action', 'hold')}`",
            f"- **触发条件**：{h.get('key_condition', '—')}",
            "",
            "---",
            "",
            "### 关键指标",
            f"- SPY: `${ind.get('spy', '—')}` vs 200MA `${ind.get('spy_ma200', '—')}` ｜ RSI(10): `{ind.get('spy_rsi10', '—')}`",
            f"- TQQQ: `${ind.get('tqqq', '—')}` vs 20MA `${ind.get('tqqq_ma20', '—')}` ｜ RSI(10): `{ind.get('tqqq_rsi10', '—')}`",
            f"- QQQ 死叉：`{'是' if ind.get('qqq_death_cross') else '否'}` ｜ QQQ RSI(2): `{ind.get('qqq_rsi2', '—')}` ｜ SQQQ RSI(10): `{ind.get('sqqq_rsi10', '—')}`",
        ]
        if order.get("action") and order.get("action") != "hold":
            lines.append(f"\n- **建议单**：`{json.dumps(order, ensure_ascii=False)}`")
        return "\n".join(lines)

    def format_tmt_card(self, snapshot: dict[str, Any]) -> str:
        t = snapshot.get("tmt", {})
        order = t.get("order") or {}
        open_pos = t.get("open_positions") or {}
        pos_str = " + ".join(f"{k} ({v:g})" for k, v in open_pos.items()) or "CASH"
        lines = [
            f"📈 **TMT 实时状态（信号日 {t.get('signal_asof', '—')}）**",
            f"- **当前持仓**：`{pos_str}` ｜ **目标持仓**：`{t.get('next_hold', '—')}`",
            f"- **动作类型**：`{t.get('action_type', '—')}` ｜ **下单动作**：`{order.get('action', 'hold')}`",
            f"- **指标**：QQQ > 200MA `{'是' if t.get('above_200') else '否'}` ｜ QQQ RSI(2) `{t.get('qqq_rsi2', '—')}` ｜ 板块宽度 `{t.get('breadth_pct', '—')}%`",
            f"- **规则说明**：{t.get('reason', '—')}",
        ]
        return "\n".join(lines)

    def format_pp_card(self, snapshot: dict[str, Any]) -> str:
        pp = snapshot.get("pp", {})
        weights = pp.get("weights") or []
        mv = pp.get("market_value")
        mv_str = f"`${mv:,.2f}`" if isinstance(mv, (int, float)) else "—"
        lines = [
            "🏛️ **Permanent Portfolio (70%) 实时状态**",
            f"- **总市值**：{mv_str} ｜ **再平衡**：`{'⚠️ 触发（超 15–35% 带）' if pp.get('rebalance_due') else '🟢 无需（均在 15–35% 带内）'}`",
        ]
        if isinstance(weights, list) and weights:
            for item in weights:
                tk = item.get("ticker", "—")
                cur = item.get("current_pct", 0.0)
                diff = item.get("diff_pp", 0.0)
                act = item.get("action", "—")
                lines.append(f"- **{tk}**：`{cur:.2f}%`（偏离 `{diff:+.2f}pp` ｜ 理论再平衡 `{act}`）")
        return "\n".join(lines)

    def run_refresh(self) -> str:
        res = self._run_ops(["refresh"], apply=False)
        return f"🔄 **行情缓存已清理**\n- 已移除 `{res.get('removed_files', 0)}` 个本地缓存文件，下次查询将拉取最新行情。"

    def run_lab(self) -> str:
        res = self._run_ops(["lab"], apply=False)
        exps = res.get("experiments") or []
        if not exps:
            return "🧪 **Lab 纸面策略**\n- 暂无记录。"
        lines = ["🧪 **Lab 纸面策略最新快照**"]
        for item in exps:
            if "error" in item:
                lines.append(f"- **{item['experiment']}**：读取出错 `{item['error']}`")
                continue
            lines.append(
                f"- **{item['experiment']}**（共 `{item['record_count']}` 条，最新 `{item.get('latest_date')}`）\n"
                f"  - 权重：`{item.get('latest_weights')}` ｜ 基准：`{item.get('baseline_weights')}`\n"
                f"  - 说明：{item.get('latest_detail') or '—'}"
            )
        return "\n".join(lines)

    def parse_tx_args(self, text: str) -> tuple[str, bool, int]:
        """Parse `/tx [all|holdem|tmt|pp] [div] [limit]`."""
        strategy = "all"
        only_div = False
        limit = 15
        for tok in text.strip().split()[1:]:
            low = tok.lower()
            if low in {"all", "holdem", "tmt", "pp"}:
                strategy = low
            elif low in {"div", "dividend", "dividends", "分红"}:
                only_div = True
            elif low.isdigit():
                limit = max(1, min(int(low), 30))
        return strategy, only_div, limit

    def build_tx_card(self, strategy: str = "all", only_div: bool = False, limit: int = 15) -> dict[str, Any]:
        sub_args = ["tx", "--strategy", strategy, "--limit", str(limit)]
        if only_div:
            sub_args.append("--only-div")
        res = self._run_ops(sub_args, apply=False)
        items = res.get("items") or []
        total = int(res.get("total_matched", 0))

        strat_label = {"all": "全部策略", "holdem": "Hold'em", "tmt": "TMT", "pp": "PP"}.get(strategy, strategy.upper())
        mode_label = " · 仅分红 💵" if only_div else ""
        title = f"📒 交易与分红流水（{strat_label}{mode_label}）"

        if not items:
            body_md = f"当前筛选（**{strat_label}{mode_label}**）下暂无记录。"
        else:
            lines = [f"共匹配 `{total}` 条，展示最近 `{len(items)}` 条："]
            for it in items:
                dt_s = it.get("date") or "—"
                st = it.get("strategy", "")
                tk = it.get("ticker", "")
                kind = it.get("kind", "")
                note = f" · {it['note']}" if it.get("note") else ""

                if kind == "DIVIDEND":
                    amt = it.get("pnl") if it.get("pnl") is not None else it.get("amount")
                    amt_s = f"`${amt:,.2f}`" if isinstance(amt, (int, float)) else "—"
                    lines.append(f"- `{dt_s}` **[{st}]** 💵 分红 **{tk}** {amt_s}{note}")
                elif kind == "DRIP":
                    sh = it.get("shares")
                    px = it.get("price")
                    amt = it.get("amount")
                    amt_s = f" (`${amt:,.2f}`)" if isinstance(amt, (int, float)) else ""
                    lines.append(f"- `{dt_s}` **[{st}]** 🔁 股息再投 **{tk}** `{sh:g}` × `${px}`{amt_s}{note}")
                elif kind == "OPEN":
                    sh = it.get("shares")
                    px = it.get("open_price")
                    lines.append(f"- `{dt_s}` **[{st}]** 📈 开仓 **{tk}** `{sh:g}` × `${px}` *(持仓中)*{note}")
                elif kind == "CLOSE":
                    sh = it.get("shares")
                    px = it.get("close_price")
                    pnl = it.get("pnl")
                    ret = it.get("return_pct")
                    pnl_s = f" ｜ PnL `${pnl:+,.2f}`" if isinstance(pnl, (int, float)) else ""
                    ret_s = f" (`{ret:+.2f}%`)" if isinstance(ret, (int, float)) else ""
                    lines.append(f"- `{dt_s}` **[{st}]** 📉 平仓 **{tk}** `{sh:g}` @ `${px}`{pnl_s}{ret_s}{note}")
                elif kind in {"BUY", "SELL"}:
                    icon = "🟢 买入" if kind == "BUY" else "🔴 卖出"
                    sh = it.get("shares")
                    px = it.get("price")
                    amt = it.get("amount")
                    amt_s = f" (`${amt:,.2f}`)" if isinstance(amt, (int, float)) else ""
                    lines.append(f"- `{dt_s}` **[{st}]** {icon} **{tk}** `{sh:g}` × `${px}`{amt_s}{note}")
            body_md = "\n".join(lines)

        def _filter_btn(label: str, f_strat: str, f_div: bool) -> dict[str, Any]:
            active = (strategy == f_strat and only_div == f_div)
            return {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "elements": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": label},
                        "type": "primary" if active else "default",
                        "width": "fill",
                        "behaviors": [
                            {
                                "type": "callback",
                                "value": {
                                    "kind": "tx_filter",
                                    "strategy": f_strat,
                                    "only_div": f_div,
                                    "limit": limit,
                                },
                            }
                        ],
                    }
                ],
            }

        return {
            "schema": "2.0",
            "config": {"wide_screen_mode": True, "update_multi": True},
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": "turquoise" if only_div else "blue",
            },
            "body": {
                "elements": [
                    {"tag": "markdown", "content": body_md},
                    {"tag": "hr"},
                    {
                        "tag": "column_set",
                        "flex_mode": "bisect",
                        "columns": [
                            _filter_btn("全部", "all", False),
                            _filter_btn("仅分红 💵", "all", True),
                        ],
                    },
                    {
                        "tag": "column_set",
                        "flex_mode": "trisect",
                        "columns": [
                            _filter_btn("Hold'em", "holdem", only_div),
                            _filter_btn("TMT", "tmt", only_div),
                            _filter_btn("PP", "pp", only_div),
                        ],
                    },
                ]
            },
        }

    # --- Write commands with 2-step preview + /confirm ---

    def _split_optional_date_and_note(self, tail: list[str]) -> tuple[str, str]:
        if not tail:
            return "", ""
        if DATE_RE.match(tail[0]):
            return tail[0], " ".join(tail[1:]).strip()
        return "", " ".join(tail).strip()

    def prepare_write(self, chat_id: str, text: str) -> str:
        if not self.is_owner(chat_id):
            return "⛔ 仅允许在已配置的个人主会话（`LARK_DEFAULT_CHAT_ID`）中执行记账写操作。"

        parts = text.strip().split()
        cmd = parts[0].lower()

        if cmd == "/open":
            if len(parts) < 5:
                return "用法：`/open <holdem|tmt> <TICKER> <SHARES> <PRICE> [YYYY-MM-DD] [备注]`\n示例：`/open holdem TQQQ 1130 53.88`"
            strategy, ticker, shares, price = parts[1].lower(), parts[2].upper(), parts[3], parts[4]
            date_str, note = self._split_optional_date_and_note(parts[5:])
            sub_args = ["open", strategy, ticker, shares, price]
            if date_str:
                sub_args.extend(["--date", date_str])
            if note:
                sub_args.extend(["--note", note])
            preview = self._run_ops(sub_args, apply=False)
            row = preview["row"]
            summary = (
                f"⚠️ **待确认：新增 {strategy.upper()} 开仓**\n\n"
                f"- 标的：`{row['Ticker']}` ｜ 股数：`{row['Shares']}` ｜ 开仓价：`${row['Open Price']}`\n"
                f"- 估算金额：`${preview['approx_value']:,.2f}` ｜ 日期：`{row['Open Date']}`\n"
                f"- 备注：`{row['Note'] or '（无）'}`\n"
                f"- 目标文件：`{Path(preview['file']).name}`"
            )

        elif cmd == "/close":
            if len(parts) < 4:
                return "用法：`/close <holdem|tmt> <TICKER> <PRICE> [YYYY-MM-DD] [备注]`\n示例：`/close holdem TQQQ 55.20`"
            strategy, ticker, price = parts[1].lower(), parts[2].upper(), parts[3]
            date_str, note = self._split_optional_date_and_note(parts[4:])
            sub_args = ["close", strategy, ticker, price]
            if date_str:
                sub_args.extend(["--date", date_str])
            if note:
                sub_args.extend(["--note", note])
            preview = self._run_ops(sub_args, apply=False)
            rows_md = "\n".join(
                f"  - 开仓 `{r['Open Date']}` @ `${r['Open Price']}` × `{r['Shares']}` 股 → 平仓 @ `${r['Close Price']}` ｜ PnL `${r['Trade PnL']:+,.2f}` (`{r['Return %']:+.2f}%`)"
                for r in preview["closed_rows"]
            )
            summary = (
                f"⚠️ **待确认：平仓 {strategy.upper()} · {ticker}**\n\n"
                f"{rows_md}\n"
                f"- 合计股数：`{preview['total_shares']}` ｜ 合计 PnL：`${preview['total_pnl']:+,.2f}`\n"
                f"- 目标文件：`{Path(preview['file']).name}`"
            )

        elif cmd == "/pp_trade":
            if len(parts) < 5:
                return "用法：`/pp_trade <buy|sell|drip> <TICKER> <SHARES> <PRICE> [YYYY-MM-DD] [备注]`\n示例：`/pp_trade buy SGOV 100 100.29` 或 `/pp_trade drip SGOV 3.8 100.25`"
            side, ticker, shares, price = parts[1].lower(), parts[2].upper(), parts[3], parts[4]
            date_str, note = self._split_optional_date_and_note(parts[5:])
            sub_args = ["pp_trade", side, ticker, shares, price]
            if date_str:
                sub_args.extend(["--date", date_str])
            if note:
                sub_args.extend(["--note", note])
            preview = self._run_ops(sub_args, apply=False)
            row = preview["row"]
            summary = (
                f"⚠️ **待确认：Permanent Portfolio {row['Action']}**\n\n"
                f"- 标的：`{row['Ticker']}` ｜ 股数：`{row['Shares']}` ｜ 价格：`${row['Price']}`\n"
                f"- 金额：`${row['Amount']:,.2f}` ｜ 日期：`{row['Date']}` ｜ 备注：`{row['Notes'] or '（无）'}`\n"
                f"- 目标文件：`{Path(preview['file']).name}`"
            )

        elif cmd in {"/dividend", "/div"}:
            if len(parts) < 4:
                return "用法：`/dividend <holdem|tmt|pp> <TICKER> <AMOUNT> [YYYY-MM-DD] [备注]`\n示例：`/dividend holdem SGOV 215.40` 或 `/dividend pp SGOV 380.12`\n（PP 红利再投请用 `/pp_trade drip <TICKER> <SHARES> <PRICE>`）"
            strategy, ticker, amount = parts[1].lower(), parts[2].upper(), parts[3]
            date_str, note = self._split_optional_date_and_note(parts[4:])
            sub_args = ["dividend", strategy, ticker, amount]
            if date_str:
                sub_args.extend(["--date", date_str])
            if note:
                sub_args.extend(["--note", note])
            preview = self._run_ops(sub_args, apply=False)
            row = preview["row"]
            div_date = row.get("Open Date") or row.get("Date")
            div_note = row.get("Note") or row.get("Notes")
            summary = (
                f"⚠️ **待确认：新增 {strategy.upper()} 分红收入**\n\n"
                f"- 标的：`{row['Ticker']}` ｜ 分红金额：`${preview['amount']:,.2f}` ｜ 日期：`{div_date}`\n"
                f"- 备注：`{div_note}`\n"
                f"- 目标文件：`{Path(preview['file']).name}`"
            )

        elif cmd == "/balance":
            if len(parts) < 2:
                return "用法：`/balance <总资产金额> [YYYY-MM-DD]`\n示例：`/balance 595000`"
            amount = parts[1]
            date_str = parts[2] if len(parts) >= 3 and DATE_RE.match(parts[2]) else ""
            sub_args = ["balance", amount]
            if date_str:
                sub_args.extend(["--date", date_str])
            preview = self._run_ops(sub_args, apply=False)
            summary = (
                "⚠️ **待确认：更新账户总资产**\n\n"
                f"- 原净值：`${preview.get('old_total', 0):,.2f}` → 新净值：`${preview['new_total']:,.2f}`\n"
                f"- 更新日期：`{preview['last_updated']}`\n"
                f"- 目标文件：`{Path(preview['file']).name}`"
            )
        else:
            return f"不支持的写操作指令：`{cmd}`"

        self.store.set_kv(
            f"pending_write:{chat_id}",
            {
                "sub_args": sub_args,
                "summary": summary,
                "created_ts": time.time(),
            },
        )
        return summary + "\n\n---\n请在 10 分钟内回复 `/confirm` 正式写入（写前自动备份），或回复 `/cancel` 取消。"

    def confirm_write(self, chat_id: str) -> str:
        if not self.is_owner(chat_id):
            return "⛔ 无权限执行 `/confirm`。"
        key = f"pending_write:{chat_id}"
        pending = self.store.get_kv(key)
        if not pending:
            return "当前没有待确认的记账操作。"
        if time.time() - float(pending.get("created_ts", 0)) > PENDING_TTL_SEC:
            self.store.set_kv(key, None)
            return "⏱️ 上一条待确认操作已超过 10 分钟自动过期，请重新发起。"

        res = self._run_ops(pending["sub_args"], apply=True)
        self.store.set_kv(key, None)
        backup_name = Path(res["backup"]).name if res.get("backup") else "（无）"
        return (
            f"✅ **已正式写入 {Path(res['file']).name}**\n"
            f"- 写前备份：`data/backups/{backup_name}`\n"
            f"- 动作：`{res.get('action')}`\n"
            "可发送 `/status` 或 `/summary` 立即核对最新结果。"
        )

    def cancel_write(self, chat_id: str) -> str:
        key = f"pending_write:{chat_id}"
        if not self.store.get_kv(key):
            return "当前没有待确认的记账操作。"
        self.store.set_kv(key, None)
        return "🗑️ 已取消待确认的记账操作，未修改任何文件。"

    # --- Interactive Lark Schema 2.0 Form Cards (/add: Step 1 Pick Strategy -> Step 2 Tailored Form) ---

    def build_add_form_card(self) -> dict[str, Any]:
        """Step 1: Let the user pick Strategy first so Step 2 shows only matching operations."""
        return {
            "schema": "2.0",
            "config": {"wide_screen_mode": True, "update_multi": True},
            "header": {
                "title": {"tag": "plain_text", "content": "📝 新增实盘记录 · 第 1 步：选择策略"},
                "template": "blue",
            },
            "body": {
                "elements": [
                    {"tag": "markdown", "content": "请先选择要记录的策略，卡片将自动展开对应操作表单："},
                    {
                        "tag": "column_set",
                        "flex_mode": "bisect",
                        "columns": [
                            {
                                "tag": "column",
                                "width": "weighted",
                                "weight": 1,
                                "elements": [
                                    {
                                        "tag": "button",
                                        "text": {"tag": "plain_text", "content": "🃏 Hold'em (10%)"},
                                        "type": "primary",
                                        "width": "fill",
                                        "behaviors": [
                                            {"type": "callback", "value": {"kind": "pick_strategy", "strategy": "holdem"}}
                                        ],
                                    }
                                ],
                            },
                            {
                                "tag": "column",
                                "width": "weighted",
                                "weight": 1,
                                "elements": [
                                    {
                                        "tag": "button",
                                        "text": {"tag": "plain_text", "content": "📈 TMT (20%)"},
                                        "type": "primary",
                                        "width": "fill",
                                        "behaviors": [
                                            {"type": "callback", "value": {"kind": "pick_strategy", "strategy": "tmt"}}
                                        ],
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "tag": "column_set",
                        "flex_mode": "bisect",
                        "columns": [
                            {
                                "tag": "column",
                                "width": "weighted",
                                "weight": 1,
                                "elements": [
                                    {
                                        "tag": "button",
                                        "text": {"tag": "plain_text", "content": "🏛️ Permanent Portfolio"},
                                        "type": "primary",
                                        "width": "fill",
                                        "behaviors": [
                                            {"type": "callback", "value": {"kind": "pick_strategy", "strategy": "pp"}}
                                        ],
                                    }
                                ],
                            },
                            {
                                "tag": "column",
                                "width": "weighted",
                                "weight": 1,
                                "elements": [
                                    {
                                        "tag": "button",
                                        "text": {"tag": "plain_text", "content": "💰 更新账户总资产"},
                                        "type": "default",
                                        "width": "fill",
                                        "behaviors": [
                                            {"type": "callback", "value": {"kind": "pick_strategy", "strategy": "balance"}}
                                        ],
                                    }
                                ],
                            },
                        ],
                    },
                ]
            },
        }

    def build_strategy_form_card(self, strategy: str) -> dict[str, Any]:
        """Step 2: Strategy-tailored form with only valid operations and fields."""
        today_et = dt.datetime.now(NY_TZ).strftime("%Y-%m-%d")
        strat = strategy.strip().lower()

        if strat == "balance":
            return {
                "schema": "2.0",
                "config": {"wide_screen_mode": True, "update_multi": True},
                "header": {
                    "title": {"tag": "plain_text", "content": "💰 更新账户总资产"},
                    "template": "blue",
                },
                "body": {
                    "elements": [
                        {
                            "tag": "form",
                            "name": "balance_form",
                            "elements": [
                                {
                                    "tag": "input",
                                    "name": "price_or_amount",
                                    "width": "fill",
                                    "label": {"tag": "plain_text", "content": "最新账户总资产（$）"},
                                    "placeholder": {"tag": "plain_text", "content": "如 595000"},
                                },
                                {"tag": "markdown", "content": "**更新日期（默认美东今日）**"},
                                {
                                    "tag": "date_picker",
                                    "name": "trade_date",
                                    "width": "fill",
                                    "initial_date": today_et,
                                    "placeholder": {"tag": "plain_text", "content": "选择日期"},
                                },
                                {
                                    "tag": "button",
                                    "name": "submit_record",
                                    "text": {"tag": "plain_text", "content": "预览并核对"},
                                    "type": "primary",
                                    "form_action_type": "submit",
                                    "behaviors": [
                                        {"type": "callback", "value": {"kind": "form_preview", "strategy": "balance", "op_type": "balance"}}
                                    ],
                                },
                            ],
                        },
                        {
                            "tag": "button",
                            "text": {"tag": "plain_text", "content": "↩️ 重选策略"},
                            "type": "default",
                            "behaviors": [{"type": "callback", "value": {"kind": "back_to_strategy"}}],
                        },
                    ]
                },
            }

        if strat == "pp":
            title = "🏛️ 新增 Permanent Portfolio 记录"
            op_options = [
                {"text": {"tag": "plain_text", "content": "🟢 买入（Buy）"}, "value": "pp_buy"},
                {"text": {"tag": "plain_text", "content": "🔴 卖出（Sell）"}, "value": "pp_sell"},
                {"text": {"tag": "plain_text", "content": "🔁 股息再投（Dividend Reinvest）"}, "value": "pp_drip"},
                {"text": {"tag": "plain_text", "content": "💵 现金分红（Cash Dividend）"}, "value": "dividend"},
            ]
            default_op = "pp_buy"
            ticker_ph = "如 GLDM / VTI / SPTL / SGOV"
            shares_label = "股数 Shares（现金分红可留空）"
            price_label = "单价 / 分红金额（$）"
            price_ph = "买卖与股息再投填单价；现金分红填总金额"
        else:
            label_name = "Hold'em" if strat == "holdem" else "TMT"
            title = f"📝 新增 {label_name} 实盘记录"
            op_options = [
                {"text": {"tag": "plain_text", "content": "📈 开仓（Open）"}, "value": "open"},
                {"text": {"tag": "plain_text", "content": "📉 平仓（Close）"}, "value": "close"},
                {"text": {"tag": "plain_text", "content": "💵 股息分红（Dividend）"}, "value": "dividend"},
            ]
            default_op = "open"
            ticker_ph = "如 TQQQ / SQQQ / SGOV / XLF"
            shares_label = "股数 Shares（平仓与分红可留空）"
            price_label = "单价 / 分红金额（$）"
            price_ph = "开平仓填单价；股息分红填分红总金额"

        return {
            "schema": "2.0",
            "config": {"wide_screen_mode": True, "update_multi": True},
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": "blue",
            },
            "body": {
                "elements": [
                    {
                        "tag": "form",
                        "name": f"add_{strat}_form",
                        "elements": [
                            {"tag": "markdown", "content": "**操作类型**"},
                            {
                                "tag": "select_static",
                                "name": "op_type",
                                "width": "fill",
                                "initial_option": default_op,
                                "placeholder": {"tag": "plain_text", "content": "选择操作类型"},
                                "options": op_options,
                            },
                            {
                                "tag": "input",
                                "name": "ticker",
                                "width": "fill",
                                "label": {"tag": "plain_text", "content": "标的 Ticker"},
                                "placeholder": {"tag": "plain_text", "content": ticker_ph},
                            },
                            {
                                "tag": "input",
                                "name": "shares",
                                "width": "fill",
                                "label": {"tag": "plain_text", "content": shares_label},
                                "placeholder": {"tag": "plain_text", "content": "如 1130 或 3.8"},
                            },
                            {
                                "tag": "input",
                                "name": "price_or_amount",
                                "width": "fill",
                                "label": {"tag": "plain_text", "content": price_label},
                                "placeholder": {"tag": "plain_text", "content": price_ph},
                            },
                            {"tag": "markdown", "content": "**日期（默认美东今日）**"},
                            {
                                "tag": "date_picker",
                                "name": "trade_date",
                                "width": "fill",
                                "initial_date": today_et,
                                "placeholder": {"tag": "plain_text", "content": "选择日期"},
                            },
                            {
                                "tag": "input",
                                "name": "note",
                                "width": "fill",
                                "label": {"tag": "plain_text", "content": "备注（可选）"},
                                "placeholder": {"tag": "plain_text", "content": "可选备注"},
                            },
                            {
                                "tag": "button",
                                "name": "submit_record",
                                "text": {"tag": "plain_text", "content": "预览并核对"},
                                "type": "primary",
                                "form_action_type": "submit",
                                "behaviors": [
                                    {"type": "callback", "value": {"kind": "form_preview", "strategy": strat}}
                                ],
                            },
                        ],
                    },
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "↩️ 重选策略"},
                        "type": "default",
                        "behaviors": [{"type": "callback", "value": {"kind": "back_to_strategy"}}],
                    },
                ]
            },
        }

    def _build_confirm_card(self, summary_md: str, token: str) -> dict[str, Any]:
        return {
            "schema": "2.0",
            "config": {"wide_screen_mode": True, "update_multi": True},
            "header": {
                "title": {"tag": "plain_text", "content": "⚠️ 核对实盘记录（待确认）"},
                "template": "orange",
            },
            "body": {
                "elements": [
                    {"tag": "markdown", "content": summary_md},
                    {"tag": "hr"},
                    {
                        "tag": "column_set",
                        "flex_mode": "bisect",
                        "columns": [
                            {
                                "tag": "column",
                                "width": "weighted",
                                "weight": 1,
                                "elements": [
                                    {
                                        "tag": "button",
                                        "text": {"tag": "plain_text", "content": "✅ 确认写入（自动备份）"},
                                        "type": "primary",
                                        "width": "fill",
                                        "behaviors": [
                                            {"type": "callback", "value": {"kind": "form_confirm", "token": token}}
                                        ],
                                    }
                                ],
                            },
                            {
                                "tag": "column",
                                "width": "weighted",
                                "weight": 1,
                                "elements": [
                                    {
                                        "tag": "button",
                                        "text": {"tag": "plain_text", "content": "❌ 取消"},
                                        "type": "default",
                                        "width": "fill",
                                        "behaviors": [
                                            {"type": "callback", "value": {"kind": "form_cancel", "token": token}}
                                        ],
                                    }
                                ],
                            },
                        ],
                    },
                ]
            },
        }

    @staticmethod
    def _build_result_card(title: str, body_md: str, template: str = "green") -> dict[str, Any]:
        return {
            "schema": "2.0",
            "config": {"wide_screen_mode": True, "update_multi": True},
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": template,
            },
            "body": {"elements": [{"tag": "markdown", "content": body_md}]},
        }

    def handle_form_preview(
        self,
        chat_id: str,
        form_value: dict[str, Any],
        action_value: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str, str]:
        """Validate form_value via dry-run and return (updated_card_or_None, toast_type, toast_msg)."""
        if not self.is_owner(chat_id):
            return None, "error", "仅允许本人主会话执行记账操作。"

        av = action_value or {}
        strategy = str(av.get("strategy") or form_value.get("strategy") or "holdem").strip().lower()
        op_type = str(form_value.get("op_type") or av.get("op_type") or ("balance" if strategy == "balance" else "open")).strip().lower()
        ticker = str(form_value.get("ticker") or "").strip().upper()
        shares = str(form_value.get("shares") or "").strip()
        price_or_amount = str(form_value.get("price_or_amount") or "").strip()
        raw_date = str(form_value.get("trade_date") or "").strip()
        date_str = raw_date[:10] if len(raw_date) >= 10 and DATE_RE.match(raw_date[:10]) else ""
        note = str(form_value.get("note") or "").strip()

        try:
            if op_type == "open":
                if strategy not in {"holdem", "tmt"}:
                    raise ValueError("开仓策略请选择 Hold'em 或 TMT（PP 请选「PP 买入」）。")
                if not ticker or not shares or not price_or_amount:
                    raise ValueError("开仓需填写：标的、股数、单价。")
                sub_args = ["open", strategy, ticker, shares, price_or_amount]
            elif op_type == "close":
                if strategy not in {"holdem", "tmt"}:
                    raise ValueError("平仓策略请选择 Hold'em 或 TMT（PP 请选「PP 卖出」）。")
                if not ticker or not price_or_amount:
                    raise ValueError("平仓需填写：标的、平仓单价。")
                sub_args = ["close", strategy, ticker, price_or_amount]
            elif op_type == "dividend":
                if strategy not in {"holdem", "tmt", "pp"}:
                    raise ValueError("分红策略请选择 Hold'em、TMT 或 PP。")
                if not ticker or not price_or_amount:
                    raise ValueError("分红需填写：标的、分红金额。")
                sub_args = ["dividend", strategy, ticker, price_or_amount]
            elif op_type in {"pp_buy", "pp_sell", "pp_drip"}:
                side = {"pp_buy": "buy", "pp_sell": "sell", "pp_drip": "drip"}[op_type]
                if not ticker or not shares or not price_or_amount:
                    raise ValueError("PP 交易需填写：标的、股数、单价。")
                sub_args = ["pp_trade", side, ticker, shares, price_or_amount]
            elif op_type == "balance":
                if not price_or_amount:
                    raise ValueError("更新总资产需在「单价/金额/总资产」栏填写总净值。")
                sub_args = ["balance", price_or_amount]
            else:
                raise ValueError(f"未知操作类型：{op_type}")

            if date_str:
                sub_args.extend(["--date", date_str])
            if note and op_type != "balance":
                sub_args.extend(["--note", note])

            preview = self._run_ops(sub_args, apply=False)
        except Exception as exc:
            return None, "error", str(exc)[:120]

        action = preview.get("action")
        if action == "open":
            row = preview["row"]
            summary = (
                f"**新增 {preview['strategy'].upper()} 开仓**\n"
                f"- 标的：`{row['Ticker']}` ｜ 股数：`{row['Shares']}` ｜ 开仓价：`${row['Open Price']}`\n"
                f"- 估算金额：`${preview['approx_value']:,.2f}` ｜ 日期：`{row['Open Date']}`\n"
                f"- 备注：`{row['Note'] or '（无）'}` ｜ 文件：`{Path(preview['file']).name}`"
            )
        elif action == "close":
            rows_md = "\n".join(
                f"  - 开仓 `{r['Open Date']}` @ `${r['Open Price']}` × `{r['Shares']}` → 平仓 @ `${r['Close Price']}` ｜ PnL `${r['Trade PnL']:+,.2f}` (`{r['Return %']:+.2f}%`)"
                for r in preview["closed_rows"]
            )
            summary = (
                f"**平仓 {preview['strategy'].upper()} · {ticker}**\n"
                f"{rows_md}\n"
                f"- 合计股数：`{preview['total_shares']}` ｜ 合计 PnL：`${preview['total_pnl']:+,.2f}`\n"
                f"- 文件：`{Path(preview['file']).name}`"
            )
        elif action == "dividend":
            row = preview["row"]
            div_date = row.get("Open Date") or row.get("Date")
            div_note = row.get("Note") or row.get("Notes")
            summary = (
                f"**新增 {preview['strategy'].upper()} 现金分红**\n"
                f"- 标的：`{row['Ticker']}` ｜ 金额：`${preview['amount']:,.2f}` ｜ 日期：`{div_date}`\n"
                f"- 备注：`{div_note}` ｜ 文件：`{Path(preview['file']).name}`"
            )
        elif action == "pp_trade":
            row = preview["row"]
            summary = (
                f"**Permanent Portfolio · {row['Action']}**\n"
                f"- 标的：`{row['Ticker']}` ｜ 股数：`{row['Shares']}` ｜ 单价：`${row['Price']}`\n"
                f"- 金额：`${row['Amount']:,.2f}` ｜ 日期：`{row['Date']}` ｜ 文件：`{Path(preview['file']).name}`"
            )
        else:
            summary = (
                "**更新账户总资产**\n"
                f"- 原净值：`${preview.get('old_total', 0):,.2f}` → 新净值：`${preview['new_total']:,.2f}`\n"
                f"- 日期：`{preview['last_updated']}` ｜ 文件：`{Path(preview['file']).name}`"
            )

        token = uuid.uuid4().hex[:12]
        self.store.set_kv(
            f"form_pending:{token}",
            {"chat_id": chat_id, "sub_args": sub_args, "summary": summary, "created_ts": time.time()},
        )
        return self._build_confirm_card(summary, token), "info", "已生成预览，请核对后点击确认写入。"

    def handle_form_confirm(self, chat_id: str, token: str) -> tuple[dict[str, Any], str, str]:
        if not self.is_owner(chat_id):
            return self._build_result_card("⛔ 无权限", "仅允许本人主会话确认写入。", "red"), "error", "无权限"
        key = f"form_pending:{token}"
        pending = self.store.get_kv(key)
        if not pending or pending.get("chat_id") != chat_id:
            return self._build_result_card("⏱️ 记录已失效", "该确认卡片已过期或已处理，请发送 `/add` 重新发起。", "grey"), "warning", "已失效"
        if time.time() - float(pending.get("created_ts", 0)) > PENDING_TTL_SEC:
            self.store.set_kv(key, None)
            return self._build_result_card("⏱️ 确认超时", "超过 10 分钟未确认已自动取消，请发送 `/add` 重新发起。", "grey"), "warning", "已超时"

        try:
            res = self._run_ops(pending["sub_args"], apply=True)
        except Exception as exc:
            return self._build_result_card("🔴 写入失败", f"执行写入时出错：\n`{exc}`", "red"), "error", str(exc)[:100]

        self.store.set_kv(key, None)
        backup_name = Path(res["backup"]).name if res.get("backup") else "（无）"
        body = (
            f"{pending['summary']}\n\n"
            f"---\n"
            f"- ✅ 已原子写入 `{Path(res['file']).name}`\n"
            f"- 💾 写前备份：`data/backups/{backup_name}`"
        )
        return self._build_result_card("✅ 已正式写入 Dashboard", body, "green"), "success", "写入成功！"

    def handle_form_cancel(self, chat_id: str, token: str) -> tuple[dict[str, Any], str, str]:
        key = f"form_pending:{token}"
        pending = self.store.get_kv(key)
        if pending and pending.get("chat_id") == chat_id:
            self.store.set_kv(key, None)
        return self._build_result_card("🗑️ 已取消", "本次实盘记录已取消，未修改任何文件。", "grey"), "info", "已取消"

    # --- Local service control (svc) ---

    def run_svc(self, chat_id: str, text: str) -> tuple[str, bool]:
        """Run allowed svc subcommands. Returns (reply_md, should_restart_self_after_reply)."""
        if not self.is_owner(chat_id):
            return "⛔ 仅允许在已配置的个人主会话中执行 `/svc` 服务运维指令。", False

        parts = text.strip().split()
        sub = parts[1].lower() if len(parts) >= 2 else "status"
        target = parts[2].lower() if len(parts) >= 3 else "all"

        if sub not in {"status", "start", "stop", "restart", "list"}:
            return "用法：`/svc [status|start|stop|restart|list] [bot|dashboard|all]`", False
        if not re.match(r"^[a-z0-9_-]+$", target):
            return f"❌ 非法服务名：`{target}`", False

        if sub == "restart" and target in {"bot", "all"}:
            return (
                f"🔄 收到 `/svc restart {target}`，先发出确认再重启后台服务（约 3 秒后自动恢复连线）。",
                True,
            )

        proc = subprocess.run(
            [str(self.svc_script), sub, target],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode != 0:
            return f"🔴 `svc {sub} {target}` 执行失败：\n```\n{out[:1500]}\n```", False
        return f"🖥️ **`svc {sub} {target}`**\n```\n{out[:2500]}\n```", False

    def trigger_self_restart(self, target: str) -> None:
        subprocess.Popen(
            [str(self.svc_script), "restart", target],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
