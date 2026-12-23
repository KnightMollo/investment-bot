from __future__ import annotations

import json
import logging
import re
import threading
from collections import deque
from datetime import datetime
from zoneinfo import ZoneInfo

import lark_oapi as lark
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from lark_oapi.api.im.v1 import (
    CreateMessageRequest,
    CreateMessageRequestBody,
    P2ImMessageReceiveV1,
)
from lark_oapi.event.callback.model.p2_card_action_trigger import (
    CallBackCard,
    CallBackToast,
    P2CardActionTrigger,
    P2CardActionTriggerResponse,
)

from .config import Settings
from .dashboard_cmds import DashboardCommander
from .governance import get_due_governance_alerts
from .llm import build_llm
from .skills.investment import InvestmentSkill
from .store import HubStore

logger = logging.getLogger(__name__)
NY_TZ = ZoneInfo("America/New_York")


class PersonalHubBot:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.store = HubStore(settings.db_path)
        self.investment = InvestmentSkill(settings)
        self.dashboard = DashboardCommander(settings, self.store)
        self._seen_ids: deque[str] = deque(maxlen=500)
        self._seen_lock = threading.Lock()
        self._provider_override: str | None = self.store.get_kv("llm_provider_override")

        domain = lark.FEISHU_DOMAIN if settings.lark_domain == "feishu" else lark.LARK_DOMAIN
        self.domain = domain
        self.api_client = (
            lark.Client.builder()
            .app_id(settings.lark_app_id)
            .app_secret(settings.lark_app_secret)
            .domain(domain)
            .log_level(lark.LogLevel.INFO)
            .build()
        )
        self.scheduler = BackgroundScheduler(timezone=NY_TZ)

    @property
    def active_provider(self) -> str:
        return self._provider_override or self.settings.llm_provider

    def _send_card(self, chat_id: str, title: str, markdown_body: str, header_color: str = "blue") -> None:
        # Split on horizontal rules so each section gets a clean native Lark divider
        sections = [s.strip() for s in re.split(r"\n\s*---+\s*\n", markdown_body[:12000]) if s.strip()]
        elements: list[dict] = []
        for idx, section in enumerate(sections):
            if idx > 0:
                elements.append({"tag": "hr"})
            elements.append({"tag": "markdown", "content": section})

        card = {
            "schema": "2.0",
            "config": {"wide_screen_mode": True, "update_multi": True},
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": header_color,
            },
            "body": {"elements": elements or [{"tag": "markdown", "content": markdown_body[:12000]}]},
        }
        req = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(chat_id)
                .msg_type("interactive")
                .content(json.dumps(card, ensure_ascii=False))
                .build()
            )
            .build()
        )
        resp = self.api_client.im.v1.message.create(req)
        if not resp.success():
            logger.warning("Card send failed (%s: %s); falling back to text", resp.code, resp.msg)
            self._send_text(chat_id, f"{title}\n\n{markdown_body}")

    def _send_raw_card(self, chat_id: str, card: dict) -> None:
        req = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(chat_id)
                .msg_type("interactive")
                .content(json.dumps(card, ensure_ascii=False))
                .build()
            )
            .build()
        )
        resp = self.api_client.im.v1.message.create(req)
        if not resp.success():
            logger.error("Raw card send failed: code=%s msg=%s", resp.code, resp.msg)
            self._send_text(chat_id, f"🔴 发送交互表单卡片失败（code={resp.code}: {resp.msg}）")

    def _send_text(self, chat_id: str, text: str) -> None:
        req = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(chat_id)
                .msg_type("text")
                .content(json.dumps({"text": text[:4000]}, ensure_ascii=False))
                .build()
            )
            .build()
        )
        resp = self.api_client.im.v1.message.create(req)
        if not resp.success():
            logger.error("Failed to send text message: code=%s msg=%s", resp.code, resp.msg)

    def _pick_header_color(self, content: str) -> str:
        if "🔴" in content:
            return "red"
        if "🟡" in content:
            return "orange"
        if "🟢" in content:
            return "green"
        return "blue"

    def _send_governance_alerts_if_due(self, chat_id: str, today_et: str) -> None:
        alerts = get_due_governance_alerts()
        if not alerts:
            return
        if self.store.get_kv("last_governance_alert_date") == today_et:
            return
        lines = ["🗓️ **固定治理日历提醒**"]
        for a in alerts:
            badge = "今天到期" if a["days_left"] == 0 else f"距今 {a['days_left']} 天"
            lines.append(f"- **[{badge} · {a['date']}] {a['title']}**：{a['detail']}")
        self._send_card(chat_id, f"治理日历提醒 · {today_et}", "\n".join(lines), header_color="purple")
        self.store.set_kv("last_governance_alert_date", today_et)

    def run_and_send_brief(self, chat_id: str, force_llm: bool = False, scheduled: bool = False) -> None:
        today_et = datetime.now(NY_TZ).strftime("%Y-%m-%d")
        if scheduled:
            self._send_governance_alerts_if_due(chat_id, today_et)
            if not self.investment.is_nyse_trading_day():
                logger.info("NYSE closed today (%s); skipping scheduled brief.", today_et)
                return
            if self.store.get_kv("last_scheduled_brief_date") == today_et:
                logger.info("Scheduled brief already sent for %s; skipping.", today_et)
                return

        try:
            snapshot = self.investment.fetch_snapshot()
            radar = self.investment.fetch_market_radar()
            llm = build_llm(self.settings, self._provider_override)
            card_md = self.investment.generate_card(snapshot, llm, force_llm=force_llm, radar=radar)
            self.store.save_daily_premarket(today_et, snapshot, card_md)
            _, title_badge, _ = self.investment.summarize_premarket_action(snapshot)
            color = self._pick_header_color(card_md)
            self._send_card(chat_id, f"美股盘前 · {title_badge} · {today_et}", card_md, header_color=color)
            self.store.add_message(chat_id, "assistant", f"[盘前卡片 {today_et}]\n{card_md}")
            if scheduled:
                self.store.set_kv("last_scheduled_brief_date", today_et)
        except Exception as exc:
            logger.exception("Failed to generate/send premarket brief")
            self._send_card(
                chat_id,
                f"🔴 盘前脚本/模型异常 · {today_et}",
                f"生成今日盘前卡片时出错：\n```\n{exc}\n```",
                header_color="red",
            )

    def run_and_send_aftermarket(self, chat_id: str, force_llm: bool = False, scheduled: bool = False) -> None:
        today_et = datetime.now(NY_TZ).strftime("%Y-%m-%d")
        if scheduled:
            if not self.investment.is_nyse_trading_day():
                logger.info("NYSE closed today (%s); skipping scheduled aftermarket summary.", today_et)
                return
            if self.store.get_kv("last_scheduled_aftermarket_date") == today_et:
                logger.info("Scheduled aftermarket summary already sent for %s; skipping.", today_et)
                return

        try:
            am_snapshot = self.investment.fetch_aftermarket_snapshot(target_date=today_et, weekly=False)
            premarket_ctx = self.store.get_daily_premarket(today_et)
            history = self.store.recent_messages(chat_id, limit=8)
            llm = build_llm(self.settings, self._provider_override)
            card_md = self.investment.generate_aftermarket_card(
                am_snapshot, premarket_ctx, history, llm, force_llm=force_llm
            )
            self.store.save_daily_aftermarket(today_et, am_snapshot, card_md)
            color = "orange" if ("⚠️" in card_md or "偏差" in card_md) else "indigo"
            self._send_card(chat_id, f"美股收盘复盘总结 · {today_et}", card_md, header_color=color)
            self.store.add_message(chat_id, "assistant", f"[收盘复盘 {today_et}]\n{card_md}")
            if scheduled:
                self.store.set_kv("last_scheduled_aftermarket_date", today_et)
        except Exception as exc:
            logger.exception("Failed to generate/send aftermarket summary")
            self._send_card(
                chat_id,
                f"🔴 盘后总结生成异常 · {today_et}",
                f"生成今日收盘复盘时出错：\n```\n{exc}\n```",
                header_color="red",
            )

    def run_and_send_weekly(self, chat_id: str, scheduled: bool = False) -> None:
        today_et = datetime.now(NY_TZ).strftime("%Y-%m-%d")
        if scheduled and self.store.get_kv("last_scheduled_weekly_date") == today_et:
            logger.info("Scheduled weekly digest already sent for %s; skipping.", today_et)
            return

        try:
            weekly_snapshot = self.investment.fetch_aftermarket_snapshot(target_date=today_et, weekly=True)
            llm = build_llm(self.settings, self._provider_override)
            card_md = self.investment.generate_weekly_card(weekly_snapshot, llm)
            self._send_card(chat_id, f"每周投资周报 · {today_et}", card_md, header_color="blue")
            self.store.add_message(chat_id, "assistant", f"[每周周报 {today_et}]\n{card_md}")
            if scheduled:
                self.store.set_kv("last_scheduled_weekly_date", today_et)
        except Exception as exc:
            logger.exception("Failed to generate/send weekly digest")
            self._send_card(
                chat_id,
                f"🔴 每周周报生成异常 · {today_et}",
                f"生成周报时出错：\n```\n{exc}\n```",
                header_color="red",
            )

    def _handle_text_async(self, chat_id: str, raw_text: str) -> None:
        # Strip @bot mention placeholders like @_user_1
        text = re.sub(r"@_user_\d+\s*", "", raw_text).strip()
        if not text:
            return

        lower = text.lower()
        if lower in {"/help", "help", "帮助", "/menu"}:
            help_md = (
                "### 1. 每日卡片与投研\n"
                "- `/brief` — 今日盘前执行卡片 + 市场雷达（`/brief force` 强制深度审计）\n"
                "- `/summary` — 收盘复盘总结（复用当日盘前上下文；别名 `/aftermarket`）\n"
                "- `/radar` — 今日市场事件雷达（四巫日/FOMC/除息日 + RSS）\n"
                "- `/weekly` — 每周投资周报（含 Lab 纸面策略进度）\n"
                "- `/idea <想法>` ｜ `/idea list` — 记录策略灵感（自动查 `Research/` 去重）\n\n"
                "---\n\n"
                "### 2. 免 Tailscale 查 Dashboard（零 LLM）\n"
                "- `/status` — 账户净值、袖套偏离与 flags\n"
                "- `/holdem` ｜ `/tmt` ｜ `/pp` — 各策略持仓、信号与关键指标\n"
                "- `/transaction` ｜ `/transaction div` — 查看最近交易与分红流水（支持卡片一键筛选）\n"
                "- `/lab` — Lab 纸面策略最新快照\n"
                "- `/refresh` — 清理本地行情缓存\n\n"
                "---\n\n"
                "### 3. 实盘记账录入（零 LLM · 推荐使用 `/add` 表单卡片）\n"
                "- **交互表单（推荐）**：`/add`（别名 `/record`）— 弹出下拉+输入框表单，点按钮即可预览并确认写入\n"
                "- **快捷命令**：`/open` ｜ `/close` ｜ `/div` ｜ `/pp_trade` ｜ `/balance` ｜ `/confirm` ｜ `/cancel`\n\n"
                "---\n\n"
                "### 4. 本机运维与会话\n"
                "- `/svc status` ｜ `/svc restart dashboard` ｜ `/svc restart bot`\n"
                "- `/provider [copilot_cli|deepseek]` ｜ `/reset` ｜ `/chatid`\n"
                "- 直接发任何文字 — 基于最新快照与 `Research/` 多轮追问\n\n"
                "💡 *提示：可在手机 Lark 长按本卡片「置顶」，随时点开复制模板；单独发 `/open`、`/close`、`/div` 也会返回该指令的详细示例。*"
            )
            self._send_card(chat_id, "Investment Bot 指令速查手册", help_md, header_color="blue")
            return

        if lower == "/chatid":
            self._send_text(chat_id, f"当前会话 chat_id：\n{chat_id}\n\n可填入 .env 的 LARK_DEFAULT_CHAT_ID。")
            return

        if lower == "/reset":
            self.store.clear_chat(chat_id)
            self._send_text(chat_id, "✅ 已清空本会话的追问上下文。")
            return

        if lower.startswith("/provider"):
            parts = text.split()
            if len(parts) == 1:
                self._send_text(
                    chat_id,
                    f"当前 LLM 后端：`{self.active_provider}`\n"
                    "可发送 `/provider copilot_cli` 或 `/provider deepseek` 切换。",
                )
                return
            target = parts[1].strip().lower()
            try:
                build_llm(self.settings, target)
            except Exception as exc:
                self._send_text(chat_id, f"❌ 无法切换到 `{target}`：{exc}")
                return
            self._provider_override = target
            self.store.set_kv("llm_provider_override", target)
            self._send_text(chat_id, f"✅ 已切换 LLM 后端为：`{target}`")
            return

        if lower == "/status":
            self._send_text(chat_id, "⏳ 正在拉取最新账户与信号快照...")
            try:
                snapshot = self.investment.fetch_snapshot()
                self.store.set_kv("latest_snapshot", snapshot)
                self._send_card(chat_id, "实时账户与信号快照", self.investment.format_quick_status(snapshot))
            except Exception as exc:
                self._send_text(chat_id, f"🔴 拉取快照失败：{exc}")
            return

        if lower in {"/holdem", "/tmt", "/pp"}:
            try:
                snapshot = self.investment.fetch_snapshot()
                self.store.set_kv("latest_snapshot", snapshot)
                if lower == "/holdem":
                    self._send_card(chat_id, "Hold'em 实时面板", self.dashboard.format_holdem_card(snapshot), header_color="blue")
                elif lower == "/tmt":
                    self._send_card(chat_id, "TMT 实时面板", self.dashboard.format_tmt_card(snapshot), header_color="blue")
                else:
                    self._send_card(chat_id, "Permanent Portfolio 实时面板", self.dashboard.format_pp_card(snapshot), header_color="blue")
            except Exception as exc:
                self._send_text(chat_id, f"🔴 查询 {lower} 失败：{exc}")
            return

        if lower in {"/transaction", "/transactions", "/tx", "/history"} or lower.startswith(
            ("/transaction ", "/transactions ", "/tx ", "/history ")
        ):
            try:
                strat, only_div, limit = self.dashboard.parse_tx_args(text)
                self._send_raw_card(chat_id, self.dashboard.build_tx_card(strategy=strat, only_div=only_div, limit=limit))
            except Exception as exc:
                self._send_text(chat_id, f"🔴 查询交易流水失败：{exc}")
            return

        if lower == "/lab":
            try:
                self._send_card(chat_id, "Lab 纸面策略", self.dashboard.run_lab(), header_color="purple")
            except Exception as exc:
                self._send_text(chat_id, f"🔴 查询 Lab 失败：{exc}")
            return

        if lower == "/refresh":
            try:
                self._send_card(chat_id, "行情缓存刷新", self.dashboard.run_refresh(), header_color="green")
            except Exception as exc:
                self._send_text(chat_id, f"🔴 清理行情缓存失败：{exc}")
            return

        if lower in {"/add", "/record"}:
            if not self.dashboard.is_owner(chat_id):
                self._send_text(chat_id, "⛔ 仅允许在已配置的个人主会话中使用 `/add` 记账表单。")
                return
            self._send_raw_card(chat_id, self.dashboard.build_add_form_card())
            return

        if lower.startswith(("/open", "/close", "/pp_trade", "/dividend", "/div", "/balance")):
            try:
                preview_md = self.dashboard.prepare_write(chat_id, text)
                if "待确认" in preview_md:
                    title, color = "Dashboard 记账预览（待确认）", "orange"
                elif preview_md.startswith("⛔"):
                    title, color = "权限限制", "red"
                else:
                    title, color = "指令用法示例", "blue"
                self._send_card(chat_id, title, preview_md, header_color=color)
            except Exception as exc:
                self._send_text(chat_id, f"🔴 记账预检失败：{exc}")
            return

        if lower == "/confirm":
            try:
                result_md = self.dashboard.confirm_write(chat_id)
                color = "green" if "✅" in result_md else "orange"
                self._send_card(chat_id, "Dashboard 记账结果", result_md, header_color=color)
            except Exception as exc:
                self._send_text(chat_id, f"🔴 写入失败：{exc}")
            return

        if lower == "/cancel":
            self._send_text(chat_id, self.dashboard.cancel_write(chat_id))
            return

        if lower == "/svc" or lower.startswith("/svc "):
            try:
                reply_md, restart_self = self.dashboard.run_svc(chat_id, text)
                self._send_card(chat_id, "本机后台服务运维（svc）", reply_md, header_color="wathet")
                if restart_self:
                    parts = text.strip().split()
                    target = parts[2].lower() if len(parts) >= 3 else "bot"
                    self.dashboard.trigger_self_restart(target)
            except Exception as exc:
                self._send_text(chat_id, f"🔴 执行 /svc 失败：{exc}")
            return

        if lower == "/radar":
            try:
                radar = self.investment.fetch_market_radar()
                self._send_card(chat_id, "今日市场事件雷达", self.investment.format_radar_card(radar), header_color="turquoise")
            except Exception as exc:
                self._send_text(chat_id, f"🔴 拉取市场雷达失败：{exc}")
            return

        if lower.startswith("/brief"):
            force = "force" in lower.split()
            self._send_text(chat_id, f"⏳ 正在运行盘前快照与事件雷达（后端: {self.active_provider}）...")
            self.run_and_send_brief(chat_id, force_llm=force, scheduled=False)
            return

        if lower.startswith("/summary") or lower.startswith("/aftermarket"):
            force = "force" in lower.split()
            self._send_text(chat_id, f"⏳ 正在生成今日收盘复盘（复用当日盘前上下文，后端: {self.active_provider}）...")
            self.run_and_send_aftermarket(chat_id, force_llm=force, scheduled=False)
            return

        if lower.startswith("/weekly"):
            self._send_text(chat_id, f"⏳ 正在生成本周投资周报（后端: {self.active_provider}）...")
            self.run_and_send_weekly(chat_id, scheduled=False)
            return

        if lower.startswith("/idea"):
            body = text[5:].strip()
            if not body or body.lower() == "list":
                self._send_card(chat_id, "策略灵感收集箱", self.investment.idea_inbox.list_recent(), header_color="purple")
                return
            self._send_text(chat_id, f"💡 收到灵感，正在检索 Research/ 去重并归档（{self.active_provider}）...")
            try:
                llm = build_llm(self.settings, self._provider_override)
                reply = self.investment.record_idea(body, llm)
                self._send_card(chat_id, "策略灵感已归档", reply, header_color="purple")
            except Exception as exc:
                logger.exception("Idea capture failed")
                self._send_text(chat_id, f"🔴 记录灵感失败：{exc}")
            return

        # Interactive follow-up
        self._send_text(chat_id, f"🤔 收到，正在基于最新快照分析（{self.active_provider}）...")
        try:
            history = self.store.recent_messages(chat_id, limit=8)
            latest_snapshot = self.store.get_kv("latest_snapshot")
            llm = build_llm(self.settings, self._provider_override)
            reply = self.investment.answer_followup(text, history, latest_snapshot, llm)
            self.store.add_message(chat_id, "user", text)
            self.store.add_message(chat_id, "assistant", reply)
            self._send_card(chat_id, "Follow-up 回复", reply, header_color="wathet")
        except Exception as exc:
            logger.exception("Follow-up failed")
            self._send_text(chat_id, f"🔴 处理追问时出错：{exc}")

    def _on_message(self, data: P2ImMessageReceiveV1) -> None:
        event = data.event
        if not event or not event.message:
            return
        msg = event.message
        msg_id = msg.message_id or ""
        with self._seen_lock:
            if msg_id in self._seen_ids:
                return
            self._seen_ids.append(msg_id)

        if msg.message_type != "text":
            return

        try:
            content_obj = json.loads(msg.content or "{}")
            text = content_obj.get("text", "")
        except json.JSONDecodeError:
            return

        chat_id = msg.chat_id
        if not chat_id:
            return

        threading.Thread(
            target=self._handle_text_async,
            args=(chat_id, text),
            daemon=True,
        ).start()

    def _on_card_action(self, data: P2CardActionTrigger) -> P2CardActionTriggerResponse:
        resp = P2CardActionTriggerResponse()
        event = data.event
        if not event or not event.action:
            return resp

        chat_id = (event.context.open_chat_id if event.context else "") or ""
        action = event.action
        val = action.value or {}
        kind = str(val.get("kind") or "")
        form_value = action.form_value or {}

        logger.info("Card callback received: kind=%s name=%s chat_id=%s", kind, action.name, chat_id)

        updated_card = None
        toast_type = "info"
        toast_msg = ""

        if kind == "pick_strategy":
            if not self.dashboard.is_owner(chat_id):
                toast_type, toast_msg = "error", "仅允许本人主会话使用记账表单。"
            else:
                updated_card = self.dashboard.build_strategy_form_card(str(val.get("strategy") or "holdem"))
        elif kind == "back_to_strategy":
            updated_card = self.dashboard.build_add_form_card()
        elif kind == "tx_filter":
            updated_card = self.dashboard.build_tx_card(
                strategy=str(val.get("strategy") or "all"),
                only_div=bool(val.get("only_div", False)),
                limit=int(val.get("limit") or 15),
            )
        elif kind == "form_preview" or action.name == "submit_record" or (form_value and not kind):
            updated_card, toast_type, toast_msg = self.dashboard.handle_form_preview(chat_id, form_value, action_value=val)
        elif kind == "form_confirm":
            updated_card, toast_type, toast_msg = self.dashboard.handle_form_confirm(chat_id, str(val.get("token") or ""))
        elif kind == "form_cancel":
            updated_card, toast_type, toast_msg = self.dashboard.handle_form_cancel(chat_id, str(val.get("token") or ""))
        else:
            return resp

        if toast_msg:
            toast = CallBackToast()
            toast.type = toast_type
            toast.content = toast_msg
            resp.toast = toast
        if updated_card is not None:
            card_obj = CallBackCard()
            card_obj.type = "raw"
            card_obj.data = updated_card
            resp.card = card_obj
        return resp

    def _setup_scheduler(self) -> None:
        if not self.settings.lark_default_chat_id:
            logger.warning(
                "LARK_DEFAULT_CHAT_ID is empty; scheduled pushes will stay idle until configured."
            )
            return

        added = False
        if self.settings.premarket_schedule_enabled:
            self.scheduler.add_job(
                self.run_and_send_brief,
                trigger=CronTrigger(
                    day_of_week="mon-fri",
                    hour=self.settings.premarket_hour_et,
                    minute=self.settings.premarket_minute_et,
                    timezone=NY_TZ,
                ),
                kwargs={"chat_id": self.settings.lark_default_chat_id, "force_llm": False, "scheduled": True},
                id="daily_premarket_brief",
                replace_existing=True,
            )
            logger.info(
                "Scheduled daily premarket brief at %02d:%02d America/New_York (Mon-Fri) -> chat_id=%s",
                self.settings.premarket_hour_et,
                self.settings.premarket_minute_et,
                self.settings.lark_default_chat_id,
            )
            added = True

        if self.settings.aftermarket_schedule_enabled:
            self.scheduler.add_job(
                self.run_and_send_aftermarket,
                trigger=CronTrigger(
                    day_of_week="mon-fri",
                    hour=self.settings.aftermarket_hour_et,
                    minute=self.settings.aftermarket_minute_et,
                    timezone=NY_TZ,
                ),
                kwargs={"chat_id": self.settings.lark_default_chat_id, "force_llm": False, "scheduled": True},
                id="daily_aftermarket_summary",
                replace_existing=True,
            )
            logger.info(
                "Scheduled daily aftermarket summary at %02d:%02d America/New_York (Mon-Fri) -> chat_id=%s",
                self.settings.aftermarket_hour_et,
                self.settings.aftermarket_minute_et,
                self.settings.lark_default_chat_id,
            )
            added = True

        if self.settings.weekly_schedule_enabled:
            self.scheduler.add_job(
                self.run_and_send_weekly,
                trigger=CronTrigger(
                    day_of_week="sat",
                    hour=self.settings.weekly_hour_et,
                    minute=self.settings.weekly_minute_et,
                    timezone=NY_TZ,
                ),
                kwargs={"chat_id": self.settings.lark_default_chat_id, "scheduled": True},
                id="weekly_digest",
                replace_existing=True,
            )
            logger.info(
                "Scheduled weekly digest at Sat %02d:%02d America/New_York -> chat_id=%s",
                self.settings.weekly_hour_et,
                self.settings.weekly_minute_et,
                self.settings.lark_default_chat_id,
            )
            added = True

        if added:
            self.scheduler.start()

    def start(self) -> None:
        if not self.settings.lark_app_id or not self.settings.lark_app_secret:
            raise SystemExit("请在 .env 中填入 LARK_APP_ID 和 LARK_APP_SECRET 后再启动。")

        self._setup_scheduler()
        handler = (
            lark.EventDispatcherHandler.builder("", "")
            .register_p2_im_message_receive_v1(self._on_message)
            .register_p2_card_action_trigger(self._on_card_action)
            .build()
        )
        ws_client = lark.ws.Client(
            self.settings.lark_app_id,
            self.settings.lark_app_secret,
            event_handler=handler,
            log_level=lark.LogLevel.INFO,
            domain=self.domain,
        )
        logger.info(
            "Starting Personal Hub Bot (domain=%s, provider=%s)...",
            self.settings.lark_domain,
            self.active_provider,
        )
        ws_client.start()
