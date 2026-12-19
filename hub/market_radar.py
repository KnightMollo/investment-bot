from __future__ import annotations

import calendar
import datetime as dt
import logging
import re
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
NY_TZ = ZoneInfo("America/New_York")

# Scheduled FOMC statement dates (2nd day of meeting) for 2026–2027
FOMC_DATES: set[str] = {
    "2026-01-28",
    "2026-03-18",
    "2026-04-29",
    "2026-06-17",
    "2026-07-29",
    "2026-09-16",
    "2026-10-28",
    "2026-12-09",
    "2027-01-27",
    "2027-03-17",
    "2027-04-28",
    "2027-06-09",
    "2027-07-28",
    "2027-09-22",
    "2027-10-27",
    "2027-12-15",
}

RSS_FEEDS: list[tuple[str, str]] = [
    ("Yahoo QQQ/SPY", "https://feeds.finance.yahoo.com/rss/2.0/headline?s=QQQ,SPY&region=US&lang=en-US"),
    ("Nasdaq Markets", "https://www.nasdaq.com/feed/rssoutbound?category=Markets"),
    ("Nasdaq ETFs", "https://www.nasdaq.com/feed/rssoutbound?category=ETFs"),
]

HIGH_SIGNAL_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\b(nasdaq[- ]?100|qqq|s&p\s*500|spy|russell\s*2000)\b.*\b(rebalanc|reconstitut|add(?:ed|ing)|join(?:s|ing)?|remov(?:ed|ing)|includ(?:ed|ing)|index)\b", re.I),
    re.compile(r"\b(rebalanc|reconstitut|join(?:s|ing)?|added to)\b.*\b(nasdaq[- ]?100|qqq|s&p\s*500|spy)\b", re.I),
    re.compile(r"\b(fomc|federal reserve|powell|rate cut|rate hike|cpi|pce|nonfarm|payroll|tariff|shutdown|quadruple witching)\b", re.I),
    re.compile(r"\b(tqqq|sqqq|upro|uvxy|sgov|vix)\b", re.I),
]


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> dt.date:
    """Return the n-th occurrence (1-based) of weekday (0=Mon..6=Sun) in year/month."""
    cal = calendar.monthcalendar(year, month)
    days = [week[weekday] for week in cal if week[weekday] != 0]
    return dt.date(year, month, days[n - 1])


def _first_weekday_of_month(year: int, month: int) -> dt.date:
    d = dt.date(year, month, 1)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d


def get_deterministic_calendar_events(target_date: dt.date | None = None) -> list[dict[str, str]]:
    """Return deterministic market-structure & macro calendar events for target_date."""
    today = target_date or dt.datetime.now(NY_TZ).date()
    events: list[dict[str, str]] = []

    iso = today.isoformat()
    if iso in FOMC_DATES:
        events.append({
            "type": "MACRO",
            "title": "FOMC 利率决议日（美东 14:00 公布）",
            "note": "下午盘波动与尾盘反转概率显著升高，仅作风险提示，不改变冻结规则。",
        })

    # Third Friday: Monthly OpEx & Quarterly Quadruple Witching / Index Rebalance
    third_fri = _nth_weekday_of_month(today.year, today.month, calendar.FRIDAY, 3)
    if today == third_fri:
        if today.month in {3, 6, 9, 12}:
            extra = " + Nasdaq-100 年度成分股调整窗口" if today.month == 12 else ""
            events.append({
                "type": "STRUCTURE",
                "title": f"四巫日（Quadruple Witching）+ 指数季度调仓生效日{extra}",
                "note": "开盘与尾盘 MOC 成交量激增，注意开盘滑点与尾盘异动。",
            })
        else:
            events.append({
                "type": "STRUCTURE",
                "title": "月度期权到期日（Monthly OpEx）",
                "note": "关注日内 gamma pin 与尾盘波动。",
            })
    elif today + dt.timedelta(days=1) == third_fri and today.month in {3, 6, 9, 12}:
        events.append({
            "type": "STRUCTURE",
            "title": "明日为四巫日与指数季度调仓日",
            "note": "提前留意 QQQ/SPY 成分股调仓引起的盘前/尾盘放量。",
        })

    # SGOV ex-dividend is typically the 1st business day of each month
    first_bday = _first_weekday_of_month(today.year, today.month)
    if today == first_bday:
        events.append({
            "type": "EX_DIV",
            "title": "SGOV 月度除息窗口（月初首个交易日）",
            "note": "SGOV 盘前/开盘机械回落约 0.3%–0.4% 属正常除息扣减，并非真实亏损。",
        })

    # Non-Farm Payrolls: typically 1st Friday of the month (美东 08:30)
    first_fri = _nth_weekday_of_month(today.year, today.month, calendar.FRIDAY, 1)
    if today == first_fri:
        events.append({
            "type": "MACRO",
            "title": "非农就业数据（NFP）常规发布日（美东 08:30）",
            "note": "盘前 08:30 公布后股指期货可能大幅跳空，注意核对盘前价与临界线。",
        })

    return events


def _parse_pubdate(raw: str | None) -> dt.datetime | None:
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(raw.strip())
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(NY_TZ)
    except Exception:
        return None


def fetch_rss_headlines(max_items: int = 5, lookback_hours: int = 36, timeout_sec: int = 5) -> list[dict[str, str]]:
    """Best-effort fetch of high-signal ETF/index/macro headlines from free RSS feeds."""
    now_et = dt.datetime.now(NY_TZ)
    cutoff = now_et - dt.timedelta(hours=lookback_hours)
    seen_titles: set[str] = set()
    results: list[dict[str, str]] = []

    for source_name, url in RSS_FEEDS:
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X) InvestmentBot/1.0"},
            )
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                xml_bytes = resp.read()
            root = ET.fromstring(xml_bytes)
        except Exception as exc:
            logger.debug("RSS fetch skipped for %s: %s", source_name, exc)
            continue

        for item in root.findall(".//item"):
            title = (item.findtext("title") or "").strip()
            if not title:
                continue
            norm = title.lower()
            if norm in seen_titles:
                continue

            pub_dt = _parse_pubdate(item.findtext("pubDate"))
            if pub_dt and pub_dt < cutoff:
                continue

            if any(pat.search(title) for pat in HIGH_SIGNAL_PATTERNS):
                seen_titles.add(norm)
                results.append({
                    "source": source_name,
                    "title": title,
                    "published_et": pub_dt.strftime("%m-%d %H:%M ET") if pub_dt else "",
                    "link": (item.findtext("link") or "").strip(),
                })
                if len(results) >= max_items:
                    return results

    return results


def collect_market_radar(
    target_date: dt.date | None = None,
    include_rss: bool = True,
) -> dict[str, Any]:
    """Collect both deterministic calendar events and filtered RSS headlines."""
    today = target_date or dt.datetime.now(NY_TZ).date()
    cal_events = get_deterministic_calendar_events(today)
    rss_items = fetch_rss_headlines() if include_rss else []
    return {
        "date": today.isoformat(),
        "calendar_events": cal_events,
        "rss_headlines": rss_items,
    }


def format_radar_markdown(radar: dict[str, Any], compact: bool = True) -> str:
    """Format market radar into clean mobile Markdown; returns empty string if nothing noteworthy."""
    cal_events = radar.get("calendar_events") or []
    rss_items = radar.get("rss_headlines") or []
    if not cal_events and not rss_items:
        return ""

    lines: list[str] = []
    if not compact:
        lines.append(f"📡 **市场事件雷达（{radar.get('date', '')} · 仅供知悉，不改变冻结规则）**")
    for ev in cal_events:
        lines.append(f"- **[{ev['type']}] {ev['title']}**：{ev['note']}")
    for item in rss_items[:3]:
        ts = f" ({item['published_et']})" if item.get("published_et") else ""
        lines.append(f"- **[RSS · {item['source']}]** {item['title']}{ts}")
    return "\n".join(lines)
