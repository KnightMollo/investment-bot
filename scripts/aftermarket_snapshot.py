"""Read-only post-market & weekly deterministic snapshot collector.

Runs with Local Dashboard's Python environment (cwd = Local Dashboard) without
modifying any strategy code, parameters, or trade logs.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

NY_TZ = ZoneInfo("America/New_York")
CORE_TICKERS = ["SPY", "QQQ", "TQQQ", "SQQQ", "UPRO", "UVXY", "SGOV", "GLDM", "VTI", "SPTL"]


def _safe_read_csv(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    try:
        df = pd.read_csv(path, encoding="utf-8-sig")
        df.columns = [str(c).strip() for c in df.columns]
        return df
    except Exception:
        return pd.DataFrame()


def _clean_record(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        if pd.isna(v):
            out[k] = None
        elif hasattr(v, "item"):
            out[k] = v.item()
        else:
            out[k] = v
    return out


def _filter_trades_by_dates(
    df: pd.DataFrame,
    date_cols: list[str],
    start_date: str,
    end_date: str,
) -> list[dict[str, Any]]:
    if df.empty:
        return []
    mask = pd.Series(False, index=df.index)
    for col in date_cols:
        if col in df.columns:
            s = df[col].astype(str).str.strip().str.slice(0, 10)
            mask = mask | ((s >= start_date) & (s <= end_date))
    matched = df[mask]
    return [_clean_record(r) for r in matched.to_dict(orient="records")]


def _collect_trades(data_dir: Path, start_date: str, end_date: str) -> dict[str, Any]:
    holdem_df = _safe_read_csv(data_dir / "holdem_trades.csv")
    tmt_df = _safe_read_csv(data_dir / "tmt_trades.csv")
    pp_df = _safe_read_csv(data_dir / "pp_transactions.csv")
    override_df = _safe_read_csv(data_dir / "ai_override_log.csv")

    holdem = _filter_trades_by_dates(holdem_df, ["Open Date", "Close Date"], start_date, end_date)
    tmt = _filter_trades_by_dates(tmt_df, ["Open Date", "Close Date"], start_date, end_date)
    pp = _filter_trades_by_dates(pp_df, ["Date"], start_date, end_date)
    overrides = _filter_trades_by_dates(override_df, ["Date"], start_date, end_date)

    traded_tickers: set[str] = set()
    for row in holdem + tmt + pp:
        tk = str(row.get("Ticker") or "").strip().upper()
        if tk and tk != "CASH":
            traded_tickers.add(tk)

    return {
        "window": {"start": start_date, "end": end_date},
        "holdem": holdem,
        "tmt": tmt,
        "pp": pp,
        "overrides": overrides,
        "total_trade_count": len(holdem) + len(tmt) + len(pp),
        "traded_tickers": sorted(traded_tickers),
    }


def _collect_market_bars(dashboard_dir: Path, tickers: list[str], lookback_days: int = 10) -> dict[str, dict[str, Any]]:
    if str(dashboard_dir) not in sys.path:
        sys.path.insert(0, str(dashboard_dir))
    from modules.market_data import fetch_prices  # type: ignore

    out: dict[str, dict[str, Any]] = {}
    for tk in dict.fromkeys(t.upper() for t in tickers if t and t.upper() != "CASH"):
        try:
            df = fetch_prices(tk)
            if df is None or df.empty:
                continue
            tail = df.tail(max(lookback_days, 7))
            last = tail.iloc[-1]
            prev = tail.iloc[-2] if len(tail) >= 2 else None
            week_ref = tail.iloc[-6] if len(tail) >= 6 else tail.iloc[0]

            last_date = pd.Timestamp(tail.index[-1]).strftime("%Y-%m-%d")
            close_px = float(last["Close"])
            open_px = float(last["Open"]) if "Open" in last and pd.notna(last["Open"]) else None
            high_px = float(last["High"]) if "High" in last and pd.notna(last["High"]) else None
            low_px = float(last["Low"]) if "Low" in last and pd.notna(last["Low"]) else None
            prev_close = float(prev["Close"]) if prev is not None and pd.notna(prev["Close"]) else None
            day_pct = round(((close_px / prev_close) - 1.0) * 100.0, 2) if prev_close else None
            intraday_pct = round(((close_px / open_px) - 1.0) * 100.0, 2) if open_px else None
            week_ref_close = float(week_ref["Close"]) if pd.notna(week_ref["Close"]) else None
            week_pct = round(((close_px / week_ref_close) - 1.0) * 100.0, 2) if week_ref_close else None

            out[tk] = {
                "date": last_date,
                "open": round(open_px, 4) if open_px is not None else None,
                "high": round(high_px, 4) if high_px is not None else None,
                "low": round(low_px, 4) if low_px is not None else None,
                "close": round(close_px, 4),
                "prev_close": round(prev_close, 4) if prev_close is not None else None,
                "day_pct": day_pct,
                "intraday_pct": intraday_pct,
                "week_5d_pct": week_pct,
            }
        except Exception as exc:
            out[tk] = {"error": str(exc)[:200]}
    return out


def _collect_lab_summaries(data_dir: Path) -> list[dict[str, Any]]:
    lab_dir = data_dir / "lab"
    if not lab_dir.exists():
        return []
    summaries: list[dict[str, Any]] = []
    for path in sorted(lab_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            records = payload.get("records") or []
            latest = records[-1] if records else {}
            first = records[0] if records else {}
            summaries.append({
                "experiment": payload.get("experiment", path.stem),
                "record_count": len(records),
                "first_date": first.get("date"),
                "latest_date": latest.get("date"),
                "latest_weights": latest.get("weights"),
                "latest_detail": latest.get("detail"),
                "baseline_weights": latest.get("baseline_weights"),
            })
        except Exception as exc:
            summaries.append({"experiment": path.stem, "error": str(exc)[:150]})
    return summaries


def _run_base_brief(dashboard_dir: Path) -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, "scripts/premarket_brief.py"],
        cwd=str(dashboard_dir),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"premarket_brief.py failed (exit {proc.returncode}): {err[:500]}")
    return json.loads(proc.stdout)


def _collect_pp_holdings(dashboard_dir: Path) -> dict[str, float]:
    """Compute current PP share holdings directly from pp_transactions.csv (read-only)."""
    if str(dashboard_dir) not in sys.path:
        sys.path.insert(0, str(dashboard_dir))
    from modules.data_utils import load_transactions  # type: ignore
    from modules.portfolio import compute_holdings  # type: ignore

    tx = load_transactions("data/pp_transactions.csv")
    if tx.empty:
        return {}
    # Pass dummy live_prices={}; we only need exact Shares per ticker.
    df = compute_holdings(tx, {})
    if df.empty:
        return {}
    return {
        str(row["Ticker"]).strip().upper(): float(row["Shares"])
        for _, row in df.iterrows()
        if float(row["Shares"]) > 0
    }


def _compute_daily_pnl(
    base_brief: dict[str, Any],
    pp_holdings: dict[str, float],
    market_bars: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Compute deterministic close-to-close daily PnL ($ and %) per strategy and total."""
    strategy_positions: dict[str, dict[str, float]] = {
        "Hold'em": {
            str(k).strip().upper(): float(v)
            for k, v in (base_brief.get("holdem", {}).get("open_positions") or {}).items()
            if float(v) > 0
        },
        "TMT": {
            str(k).strip().upper(): float(v)
            for k, v in (base_brief.get("tmt", {}).get("open_positions") or {}).items()
            if float(v) > 0
        },
        "Permanent Portfolio": pp_holdings,
    }

    by_strategy: dict[str, dict[str, Any]] = {}
    total_pnl = 0.0
    total_prev_mv = 0.0
    total_close_mv = 0.0

    for strat_name, positions in strategy_positions.items():
        strat_pnl = 0.0
        strat_prev_mv = 0.0
        strat_close_mv = 0.0
        legs: list[dict[str, Any]] = []

        for tk, shares in positions.items():
            bar = market_bars.get(tk) or {}
            close_px = bar.get("close")
            prev_px = bar.get("prev_close")
            if isinstance(close_px, (int, float)) and isinstance(prev_px, (int, float)):
                prev_mv = shares * float(prev_px)
                close_mv = shares * float(close_px)
                pnl = close_mv - prev_mv
                pct = ((float(close_px) / float(prev_px)) - 1.0) * 100.0 if prev_px else 0.0
                strat_prev_mv += prev_mv
                strat_close_mv += close_mv
                strat_pnl += pnl
                legs.append({
                    "ticker": tk,
                    "shares": round(shares, 4),
                    "prev_close": round(float(prev_px), 4),
                    "close": round(float(close_px), 4),
                    "pnl_usd": round(pnl, 2),
                    "day_pct": round(pct, 2),
                })

        strat_pct = (strat_pnl / strat_prev_mv * 100.0) if strat_prev_mv > 0 else 0.0
        by_strategy[strat_name] = {
            "pnl_usd": round(strat_pnl, 2),
            "pnl_pct": round(strat_pct, 2),
            "prev_mv": round(strat_prev_mv, 2),
            "close_mv": round(strat_close_mv, 2),
            "legs": legs,
        }
        total_pnl += strat_pnl
        total_prev_mv += strat_prev_mv
        total_close_mv += strat_close_mv

    total_pct = (total_pnl / total_prev_mv * 100.0) if total_prev_mv > 0 else 0.0
    return {
        "total_pnl_usd": round(total_pnl, 2),
        "total_pnl_pct": round(total_pct, 2),
        "total_prev_mv": round(total_prev_mv, 2),
        "total_close_mv": round(total_close_mv, 2),
        "by_strategy": by_strategy,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dashboard-dir", required=True)
    parser.add_argument("--date", default="", help="Target date YYYY-MM-DD (defaults to today ET)")
    parser.add_argument("--weekly", action="store_true", help="Collect 7-day weekly window + Lab snapshots")
    args = parser.parse_args()

    dashboard_dir = Path(args.dashboard_dir).resolve()
    data_dir = dashboard_dir / "data"
    now_et = dt.datetime.now(NY_TZ)
    target_date = args.date.strip() or now_et.strftime("%Y-%m-%d")

    if args.weekly:
        end_dt = dt.date.fromisoformat(target_date)
        start_date = (end_dt - dt.timedelta(days=6)).isoformat()
    else:
        start_date = target_date

    base_brief = _run_base_brief(dashboard_dir)
    trades = _collect_trades(data_dir, start_date, target_date)
    pp_holdings = _collect_pp_holdings(dashboard_dir)

    # Include currently held tickers from base_brief and PP
    extra_tickers = list(trades["traded_tickers"]) + list(pp_holdings.keys())
    for strat_key in ("holdem", "tmt"):
        strat = base_brief.get(strat_key, {})
        open_pos = strat.get("open_positions")
        if isinstance(open_pos, dict):
            extra_tickers.extend(str(k).strip().upper() for k in open_pos.keys())
        nh = strat.get("next_hold")
        if isinstance(nh, str):
            for token in nh.replace("+", " ").replace("/", " ").split():
                clean = token.strip().upper()
                if clean.isalpha() and 1 <= len(clean) <= 5 and clean != "CASH":
                    extra_tickers.append(clean)

    market_bars = _collect_market_bars(dashboard_dir, CORE_TICKERS + extra_tickers)
    daily_pnl = _compute_daily_pnl(base_brief, pp_holdings, market_bars)

    payload: dict[str, Any] = {
        "mode": "weekly" if args.weekly else "aftermarket",
        "generated_at_et": now_et.strftime("%Y-%m-%d %H:%M ET"),
        "target_date": target_date,
        "trades": trades,
        "market_bars": market_bars,
        "daily_pnl": daily_pnl,
        "post_close_brief": base_brief,
    }
    if args.weekly:
        payload["lab"] = _collect_lab_summaries(data_dir)

    print(json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    main()
