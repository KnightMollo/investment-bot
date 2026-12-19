from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")

GOVERNANCE_MILESTONES: list[dict[str, str]] = [
    {
        "date": "2027-01-08",
        "title": "例行季度权重检查",
        "detail": "检查 70/10/20 资金分配与各袖套偏离（默认维持 70/10/20 不变）。",
    },
    {
        "date": "2027-02-25",
        "title": "Lab `tmt-trend-only-v2` 观察满 3 个月",
        "detail": "复核 Lab 纸面快照 3 个月实盘前瞻表现，决定是否纳入 Q1 正式评审。",
    },
    {
        "date": "2027-04-02",
        "title": "Q1 季报 + `ai_override_log.csv` 总审计（解冻后首次正式复核）",
        "detail": "规则冷静冻期已于 2027-03-31 结束，汇总 Q1 收益、Override 盈亏差与 `/idea` 备忘录统一评估。",
    },
    {
        "date": "2027-05-01",
        "title": "年度策略去留复核",
        "detail": "年度总复盘：评估 Hold'em / TMT / PP 策略去留与组合框架。",
    },
]


def get_due_governance_alerts(target_date: dt.date | None = None) -> list[dict[str, Any]]:
    """Return milestones that are due today (T-0) or in 3 days (T-3)."""
    today = target_date or dt.datetime.now(NY_TZ).date()
    alerts: list[dict[str, Any]] = []
    for item in GOVERNANCE_MILESTONES:
        milestone_dt = dt.date.fromisoformat(item["date"])
        delta = (milestone_dt - today).days
        if delta in {0, 3}:
            alerts.append({
                **item,
                "days_left": delta,
                "tag": "TODAY" if delta == 0 else "T-3",
            })
    return alerts


def get_next_milestone(target_date: dt.date | None = None) -> dict[str, Any] | None:
    today = target_date or dt.datetime.now(NY_TZ).date()
    upcoming = []
    for item in GOVERNANCE_MILESTONES:
        milestone_dt = dt.date.fromisoformat(item["date"])
        delta = (milestone_dt - today).days
        if delta >= 0:
            upcoming.append({**item, "days_left": delta})
    return min(upcoming, key=lambda x: x["days_left"]) if upcoming else None


class IdeaInbox:
    """Stores strategy ideas in local gitignored markdown for post-freeze review."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, idea_text: str, research_note: str) -> None:
        now_et = dt.datetime.now(NY_TZ).strftime("%Y-%m-%d %H:%M ET")
        header = "# 策略灵感收集箱（规则冷静冻期暂存，留待正式复核日统一评估）\n\n"
        if not self.path.exists():
            self.path.write_text(header, encoding="utf-8")
        entry = (
            f"## {now_et}\n"
            f"- **灵感**：{idea_text.strip()}\n"
            f"- **Research 初筛**：{research_note.strip()}\n\n"
        )
        with self.path.open("a", encoding="utf-8") as f:
            f.write(entry)

    def list_recent(self, limit: int = 8) -> str:
        if not self.path.exists():
            return "灵感收集箱目前为空。发送 `/idea 你的想法` 即可记录（自动查 `Research/` 去重）。"
        text = self.path.read_text(encoding="utf-8")
        blocks = [b.strip() for b in text.split("\n## ") if b.strip()]
        if blocks and blocks[0].startswith("# "):
            blocks = blocks[1:]
        if not blocks:
            return "灵感收集箱目前为空。"
        recent = blocks[-limit:]
        formatted = [f"## {b}" for b in reversed(recent)]
        return "\n\n".join(formatted)
