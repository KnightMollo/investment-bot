"""Deterministic Dashboard operations CLI (zero LLM).

Runs inside Local Dashboard's Python environment and reuses its CsvRepository,
file locks, write_json, and clear_price_cache without modifying any strategy code.
Supports --dry-run (preview) and --apply (backup + atomic write).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sys
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

NY_TZ = ZoneInfo("America/New_York")

STRATEGY_FILES = {
    "holdem": "data/holdem_trades.csv",
    "tmt": "data/tmt_trades.csv",
}
TRADE_COLUMNS = [
    "Ticker",
    "Open Date",
    "Close Date",
    "Open Price",
    "Close Price",
    "Shares",
    "Note",
    "Trade PnL",
    "Return %",
]
PP_FILE = "data/pp_transactions.csv"
PP_COLUMNS = ["Date", "Ticker", "Action", "Shares", "Price", "Notes", "Amount"]
ACCOUNT_FILE = "data/account_positions.json"


def _today_et() -> str:
    return dt.datetime.now(NY_TZ).strftime("%Y-%m-%d")


def _validate_date(raw: str) -> str:
    val = raw.strip() if raw else _today_et()
    dt.date.fromisoformat(val)
    return val


def _backup_file(src: Path, backup_dir: Path | None) -> str | None:
    if not backup_dir or not src.exists():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = dt.datetime.now(NY_TZ).strftime("%Y%m%d_%H%M%S")
    dst = backup_dir / f"{src.stem}_{ts}{src.suffix}"
    shutil.copy2(src, dst)
    return str(dst)


def _cmd_refresh(dashboard_dir: Path) -> dict[str, Any]:
    from modules.market_data import clear_price_cache  # type: ignore

    removed = int(clear_price_cache())
    return {"ok": True, "action": "refresh", "removed_files": removed}


def _cmd_lab(dashboard_dir: Path) -> dict[str, Any]:
    lab_dir = dashboard_dir / "data" / "lab"
    items: list[dict[str, Any]] = []
    if lab_dir.exists():
        for path in sorted(lab_dir.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                records = payload.get("records") or []
                latest = records[-1] if records else {}
                items.append({
                    "experiment": payload.get("experiment", path.stem),
                    "record_count": len(records),
                    "latest_date": latest.get("date"),
                    "latest_weights": latest.get("weights"),
                    "baseline_weights": latest.get("baseline_weights"),
                    "latest_detail": latest.get("detail"),
                })
            except Exception as exc:
                items.append({"experiment": path.stem, "error": str(exc)[:150]})
    return {"ok": True, "action": "lab", "experiments": items}


def _cmd_open(
    dashboard_dir: Path,
    strategy: str,
    ticker: str,
    shares: float,
    price: float,
    trade_date: str,
    note: str,
    apply: bool,
    backup_dir: Path | None,
) -> dict[str, Any]:
    from modules.csv_repository import CsvRepository  # type: ignore

    strat = strategy.lower()
    if strat not in STRATEGY_FILES:
        raise ValueError(f"strategy must be 'holdem' or 'tmt', got {strategy!r}")
    tk = ticker.strip().upper()
    if not tk or not tk.replace(".", "").isalnum():
        raise ValueError(f"invalid ticker: {ticker!r}")
    if shares <= 0 or price <= 0:
        raise ValueError("shares and price must be positive numbers")

    date_str = _validate_date(trade_date)
    csv_path = dashboard_dir / STRATEGY_FILES[strat]
    row = {
        "Ticker": tk,
        "Open Date": date_str,
        "Close Date": "",
        "Open Price": round(float(price), 4),
        "Close Price": "",
        "Shares": round(float(shares), 4),
        "Note": note.strip(),
        "Trade PnL": "",
        "Return %": "",
    }
    approx_value = round(float(shares) * float(price), 2)

    backup_path = None
    if apply:
        backup_path = _backup_file(csv_path, backup_dir)
        repo = CsvRepository(csv_path, columns=TRADE_COLUMNS)
        repo.append(row)

    return {
        "ok": True,
        "applied": apply,
        "action": "open",
        "strategy": strat,
        "file": str(csv_path),
        "backup": backup_path,
        "row": row,
        "approx_value": approx_value,
    }


def _cmd_close(
    dashboard_dir: Path,
    strategy: str,
    ticker: str,
    price: float,
    trade_date: str,
    note: str,
    apply: bool,
    backup_dir: Path | None,
) -> dict[str, Any]:
    from modules.csv_repository import CsvRepository  # type: ignore

    strat = strategy.lower()
    if strat not in STRATEGY_FILES:
        raise ValueError(f"strategy must be 'holdem' or 'tmt', got {strategy!r}")
    tk = ticker.strip().upper()
    if price <= 0:
        raise ValueError("close price must be a positive number")

    date_str = _validate_date(trade_date)
    csv_path = dashboard_dir / STRATEGY_FILES[strat]
    repo = CsvRepository(csv_path, columns=TRADE_COLUMNS)
    df = repo.read()
    if df.empty:
        raise ValueError(f"{strat} 交易表为空，未找到可平仓的 {tk} 持仓。")

    is_open = df["Close Date"].isna() | df["Close Date"].astype(str).str.strip().eq("")
    is_ticker = df["Ticker"].fillna("").astype(str).str.strip().str.upper().eq(tk)
    matches = df[is_open & is_ticker]
    if matches.empty:
        open_list = sorted(df.loc[is_open, "Ticker"].dropna().astype(str).str.upper().unique().tolist())
        raise ValueError(f"{strat} 当前没有未平仓的 {tk}（当前持仓：{', '.join(open_list) or '无'}）。")

    closed_preview: list[dict[str, Any]] = []
    for idx, r in matches.iterrows():
        open_px = float(r["Open Price"])
        shares = float(r["Shares"])
        pnl = round((float(price) - open_px) * shares, 2)
        ret_pct = round(((float(price) / open_px) - 1.0) * 100.0, 2) if open_px > 0 else 0.0
        existing_note = "" if pd.isna(r.get("Note")) else str(r.get("Note")).strip()
        merged_note = f"{existing_note} | {note.strip()}".strip(" |") if note.strip() else existing_note
        closed_preview.append({
            "row_index": int(idx),
            "Ticker": tk,
            "Open Date": str(r["Open Date"]),
            "Close Date": date_str,
            "Open Price": open_px,
            "Close Price": round(float(price), 4),
            "Shares": shares,
            "Trade PnL": pnl,
            "Return %": ret_pct,
            "Note": merged_note,
        })

    backup_path = None
    if apply:
        backup_path = _backup_file(csv_path, backup_dir)
        for item in closed_preview:
            updated = repo.update_first(
                match={"Ticker": tk, "Open Date": item["Open Date"]},
                require_blank=["Close Date"],
                updates={
                    "Close Date": item["Close Date"],
                    "Close Price": item["Close Price"],
                    "Trade PnL": item["Trade PnL"],
                    "Return %": item["Return %"],
                    "Note": item["Note"],
                },
            )
            if not updated:
                raise RuntimeError(f"平仓更新失败：{tk} (Open Date={item['Open Date']})")

    total_pnl = round(sum(x["Trade PnL"] for x in closed_preview), 2)
    total_shares = round(sum(x["Shares"] for x in closed_preview), 4)
    return {
        "ok": True,
        "applied": apply,
        "action": "close",
        "strategy": strat,
        "file": str(csv_path),
        "backup": backup_path,
        "closed_rows": closed_preview,
        "total_shares": total_shares,
        "total_pnl": total_pnl,
    }


def _cmd_pp_trade(
    dashboard_dir: Path,
    side: str,
    ticker: str,
    shares: float,
    price: float,
    trade_date: str,
    note: str,
    apply: bool,
    backup_dir: Path | None,
) -> dict[str, Any]:
    from modules.csv_repository import CsvRepository  # type: ignore

    side_low = side.strip().lower()
    if side_low == "buy":
        side_norm = "Buy"
    elif side_low == "sell":
        side_norm = "Sell"
    elif side_low in {"drip", "reinvest", "dividend_reinvest"}:
        side_norm = "Dividend Reinvest"
    else:
        raise ValueError(f"side must be 'buy', 'sell', or 'drip', got {side!r}")
    tk = ticker.strip().upper()
    if shares <= 0 or price <= 0:
        raise ValueError("shares and price must be positive numbers")

    date_str = _validate_date(trade_date)
    csv_path = dashboard_dir / PP_FILE
    amount = round(float(shares) * float(price), 2)
    row = {
        "Date": date_str,
        "Ticker": tk,
        "Action": side_norm,
        "Shares": round(float(shares), 4),
        "Price": round(float(price), 4),
        "Notes": note.strip(),
        "Amount": amount,
    }

    backup_path = None
    if apply:
        backup_path = _backup_file(csv_path, backup_dir)
        repo = CsvRepository(csv_path, columns=PP_COLUMNS)
        repo.append(row)

    return {
        "ok": True,
        "applied": apply,
        "action": "pp_trade",
        "file": str(csv_path),
        "backup": backup_path,
        "row": row,
    }


def _cmd_dividend(
    dashboard_dir: Path,
    strategy: str,
    ticker: str,
    amount: float,
    trade_date: str,
    note: str,
    apply: bool,
    backup_dir: Path | None,
) -> dict[str, Any]:
    from modules.csv_repository import CsvRepository  # type: ignore

    strat = strategy.strip().lower()
    tk = ticker.strip().upper()
    if not tk or not tk.replace(".", "").isalnum():
        raise ValueError(f"invalid ticker: {ticker!r}")
    if amount <= 0:
        raise ValueError("dividend amount must be positive")

    date_str = _validate_date(trade_date)
    amt = round(float(amount), 2)
    raw_note = note.strip()
    div_note = raw_note if raw_note.lower().startswith("dividend") else (f"Dividend {raw_note}".strip() if raw_note else "Dividend")

    if strat in STRATEGY_FILES:
        csv_path = dashboard_dir / STRATEGY_FILES[strat]
        row: dict[str, Any] = {
            "Ticker": tk,
            "Open Date": date_str,
            "Close Date": date_str,
            "Open Price": "",
            "Close Price": "",
            "Shares": "",
            "Note": div_note,
            "Trade PnL": amt,
            "Return %": "",
        }
        backup_path = None
        if apply:
            backup_path = _backup_file(csv_path, backup_dir)
            repo = CsvRepository(csv_path, columns=TRADE_COLUMNS)
            created = repo.append_if_absent(
                row,
                match={"Ticker": tk, "Open Date": date_str, "Close Date": date_str, "Trade PnL": amt, "Note": div_note},
            )
            if not created:
                raise ValueError(f"该笔分红已存在：{strat.upper()} {tk} ${amt:,.2f} ({date_str})")
    elif strat == "pp":
        csv_path = dashboard_dir / PP_FILE
        row = {
            "Date": date_str,
            "Ticker": tk,
            "Action": "Dividend",
            "Shares": 0.0,
            "Price": 0.0,
            "Notes": div_note,
            "Amount": amt,
        }
        backup_path = None
        if apply:
            backup_path = _backup_file(csv_path, backup_dir)
            repo = CsvRepository(csv_path, columns=PP_COLUMNS)
            created = repo.append_if_absent(
                row,
                match={"Date": date_str, "Ticker": tk, "Action": "Dividend", "Amount": amt},
            )
            if not created:
                raise ValueError(f"该笔 PP 分红已存在：{tk} ${amt:,.2f} ({date_str})")
    else:
        raise ValueError(f"strategy must be 'holdem', 'tmt', or 'pp', got {strategy!r}")

    return {
        "ok": True,
        "applied": apply,
        "action": "dividend",
        "strategy": strat,
        "file": str(csv_path),
        "backup": backup_path,
        "row": row,
        "amount": amt,
    }


def _cmd_tx(
    dashboard_dir: Path,
    strategy: str,
    only_div: bool,
    limit: int,
) -> dict[str, Any]:
    from modules.csv_repository import CsvRepository  # type: ignore

    strat_filter = strategy.strip().lower()
    if strat_filter not in {"all", "holdem", "tmt", "pp"}:
        raise ValueError(f"strategy must be all/holdem/tmt/pp, got {strategy!r}")
    max_rows = max(1, min(int(limit), 30))

    items: list[dict[str, Any]] = []

    def _safe_str(v: Any) -> str:
        return "" if pd.isna(v) else str(v).strip()

    def _safe_float(v: Any) -> float | None:
        if pd.isna(v) or str(v).strip() == "":
            return None
        try:
            return float(v)
        except Exception:
            return None

    for strat_key in ("holdem", "tmt"):
        if strat_filter not in {"all", strat_key}:
            continue
        csv_path = dashboard_dir / STRATEGY_FILES[strat_key]
        if not csv_path.exists():
            continue
        df = CsvRepository(csv_path, columns=TRADE_COLUMNS).read()
        for idx, r in df.iterrows():
            tk = _safe_str(r.get("Ticker")).upper()
            open_dt = _safe_str(r.get("Open Date"))[:10]
            close_dt = _safe_str(r.get("Close Date"))[:10]
            note = _safe_str(r.get("Note"))
            pnl = _safe_float(r.get("Trade PnL"))
            ret = _safe_float(r.get("Return %"))
            shares = _safe_float(r.get("Shares"))
            open_px = _safe_float(r.get("Open Price"))
            close_px = _safe_float(r.get("Close Price"))

            is_div = "dividend" in note.lower()
            if only_div and not is_div:
                continue

            sort_date = close_dt or open_dt
            if is_div:
                kind = "DIVIDEND"
            elif close_dt:
                kind = "CLOSE"
            else:
                kind = "OPEN"

            items.append({
                "strategy": strat_key.upper(),
                "date": sort_date,
                "open_date": open_dt,
                "close_date": close_dt,
                "kind": kind,
                "is_div": is_div,
                "ticker": tk,
                "shares": shares,
                "open_price": open_px,
                "close_price": close_px,
                "pnl": pnl,
                "return_pct": ret,
                "note": note,
                "_order": int(idx),
            })

    if strat_filter in {"all", "pp"}:
        pp_path = dashboard_dir / PP_FILE
        if pp_path.exists():
            df = CsvRepository(pp_path, columns=PP_COLUMNS).read()
            for idx, r in df.iterrows():
                tk = _safe_str(r.get("Ticker")).upper()
                dt_str = _safe_str(r.get("Date"))[:10]
                action = _safe_str(r.get("Action"))
                notes = _safe_str(r.get("Notes"))
                shares = _safe_float(r.get("Shares"))
                price = _safe_float(r.get("Price"))
                amount = _safe_float(r.get("Amount"))
                if amount is None and shares is not None and price is not None:
                    amount = round(shares * price, 2)

                act_low = action.lower()
                is_div = ("dividend" in act_low) or ("dividend" in notes.lower())
                if only_div and not is_div:
                    continue

                if act_low == "dividend reinvest":
                    kind = "DRIP"
                elif is_div:
                    kind = "DIVIDEND"
                elif act_low == "sell":
                    kind = "SELL"
                else:
                    kind = "BUY"

                items.append({
                    "strategy": "PP",
                    "date": dt_str,
                    "kind": kind,
                    "is_div": is_div,
                    "ticker": tk,
                    "shares": shares,
                    "price": price,
                    "amount": amount,
                    "note": notes,
                    "_order": int(idx),
                })

    items.sort(key=lambda x: (x.get("date") or "", x.get("_order", 0)), reverse=True)
    for it in items:
        it.pop("_order", None)

    return {
        "ok": True,
        "action": "tx",
        "strategy": strat_filter,
        "only_div": only_div,
        "total_matched": len(items),
        "items": items[:max_rows],
    }


def _cmd_balance(
    dashboard_dir: Path,
    amount: float,
    trade_date: str,
    apply: bool,
    backup_dir: Path | None,
) -> dict[str, Any]:
    from modules.data_utils import load_json, write_json  # type: ignore

    if amount <= 0:
        raise ValueError("balance amount must be positive")
    date_str = _validate_date(trade_date)
    json_path = dashboard_dir / ACCOUNT_FILE
    current = load_json(json_path, {"individual": {"total": 0, "last_updated": ""}})
    old_total = current.get("individual", {}).get("total")
    updated = dict(current)
    updated["individual"] = {
        **dict(current.get("individual") or {}),
        "total": round(float(amount), 2),
        "last_updated": date_str,
    }

    backup_path = None
    if apply:
        backup_path = _backup_file(json_path, backup_dir)
        write_json(json_path, updated)

    return {
        "ok": True,
        "applied": apply,
        "action": "balance",
        "file": str(json_path),
        "backup": backup_path,
        "old_total": old_total,
        "new_total": round(float(amount), 2),
        "last_updated": date_str,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dashboard-dir", required=True)
    parser.add_argument("--backup-dir", default="")
    parser.add_argument("--apply", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("refresh")
    sub.add_parser("lab")

    p_open = sub.add_parser("open")
    p_open.add_argument("strategy")
    p_open.add_argument("ticker")
    p_open.add_argument("shares", type=float)
    p_open.add_argument("price", type=float)
    p_open.add_argument("--date", default="")
    p_open.add_argument("--note", default="")

    p_close = sub.add_parser("close")
    p_close.add_argument("strategy")
    p_close.add_argument("ticker")
    p_close.add_argument("price", type=float)
    p_close.add_argument("--date", default="")
    p_close.add_argument("--note", default="")

    p_pp = sub.add_parser("pp_trade")
    p_pp.add_argument("side")
    p_pp.add_argument("ticker")
    p_pp.add_argument("shares", type=float)
    p_pp.add_argument("price", type=float)
    p_pp.add_argument("--date", default="")
    p_pp.add_argument("--note", default="")

    p_div = sub.add_parser("dividend")
    p_div.add_argument("strategy")
    p_div.add_argument("ticker")
    p_div.add_argument("amount", type=float)
    p_div.add_argument("--date", default="")
    p_div.add_argument("--note", default="")

    p_tx = sub.add_parser("tx")
    p_tx.add_argument("--strategy", default="all")
    p_tx.add_argument("--only-div", action="store_true")
    p_tx.add_argument("--limit", type=int, default=15)

    p_bal = sub.add_parser("balance")
    p_bal.add_argument("amount", type=float)
    p_bal.add_argument("--date", default="")

    args = parser.parse_args()
    dashboard_dir = Path(args.dashboard_dir).resolve()
    backup_dir = Path(args.backup_dir).resolve() if args.backup_dir else None
    if str(dashboard_dir) not in sys.path:
        sys.path.insert(0, str(dashboard_dir))

    try:
        if args.cmd == "refresh":
            res = _cmd_refresh(dashboard_dir)
        elif args.cmd == "lab":
            res = _cmd_lab(dashboard_dir)
        elif args.cmd == "tx":
            res = _cmd_tx(dashboard_dir, args.strategy, args.only_div, args.limit)
        elif args.cmd == "open":
            res = _cmd_open(dashboard_dir, args.strategy, args.ticker, args.shares, args.price, args.date, args.note, args.apply, backup_dir)
        elif args.cmd == "close":
            res = _cmd_close(dashboard_dir, args.strategy, args.ticker, args.price, args.date, args.note, args.apply, backup_dir)
        elif args.cmd == "pp_trade":
            res = _cmd_pp_trade(dashboard_dir, args.side, args.ticker, args.shares, args.price, args.date, args.note, args.apply, backup_dir)
        elif args.cmd == "dividend":
            res = _cmd_dividend(dashboard_dir, args.strategy, args.ticker, args.amount, args.date, args.note, args.apply, backup_dir)
        elif args.cmd == "balance":
            res = _cmd_balance(dashboard_dir, args.amount, args.date, args.apply, backup_dir)
        else:
            raise ValueError(f"Unknown command: {args.cmd}")
        print(json.dumps(res, ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()
