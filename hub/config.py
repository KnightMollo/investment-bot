from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Settings:
    lark_domain: str
    lark_app_id: str
    lark_app_secret: str
    lark_default_chat_id: str
    llm_provider: str
    copilot_bin: str
    copilot_model: str
    copilot_timeout_sec: int
    deepseek_api_key: str
    deepseek_base_url: str
    deepseek_model: str
    investment_root: Path
    investment_python: Path
    premarket_schedule_enabled: bool
    premarket_hour_et: int
    premarket_minute_et: int
    aftermarket_schedule_enabled: bool
    aftermarket_hour_et: int
    aftermarket_minute_et: int
    weekly_schedule_enabled: bool
    weekly_hour_et: int
    weekly_minute_et: int
    market_radar_enabled: bool
    market_radar_rss_enabled: bool
    db_path: Path
    ideas_path: Path

    @classmethod
    def load(cls, env_path: Path | None = None) -> "Settings":
        load_dotenv(env_path or (PROJECT_ROOT / ".env"), override=False)
        return cls(
            lark_domain=os.getenv("LARK_DOMAIN", "lark").strip().lower(),
            lark_app_id=os.getenv("LARK_APP_ID", "").strip(),
            lark_app_secret=os.getenv("LARK_APP_SECRET", "").strip(),
            lark_default_chat_id=os.getenv("LARK_DEFAULT_CHAT_ID", "").strip(),
            llm_provider=os.getenv("LLM_PROVIDER", "copilot_cli").strip().lower(),
            copilot_bin=os.getenv("COPILOT_BIN", "/opt/homebrew/bin/copilot").strip(),
            copilot_model=os.getenv("COPILOT_MODEL", "").strip(),
            copilot_timeout_sec=int(os.getenv("COPILOT_TIMEOUT_SEC", "240")),
            deepseek_api_key=os.getenv("DEEPSEEK_API_KEY", "").strip(),
            deepseek_base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip(),
            deepseek_model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip(),
            investment_root=Path(
                os.getenv("INVESTMENT_ROOT", "/Volumes/Work/Projects/Investment")
            ),
            investment_python=Path(
                os.getenv(
                    "INVESTMENT_PYTHON",
                    "/Volumes/Work/Projects/Investment/Local Dashboard/.venv/bin/python",
                )
            ),
            premarket_schedule_enabled=os.getenv(
                "PREMARKET_SCHEDULE_ENABLED", "true"
            ).strip().lower()
            in {"1", "true", "yes", "on"},
            premarket_hour_et=int(os.getenv("PREMARKET_HOUR_ET", "9")),
            premarket_minute_et=int(os.getenv("PREMARKET_MINUTE_ET", "10")),
            aftermarket_schedule_enabled=os.getenv(
                "AFTERMARKET_SCHEDULE_ENABLED", "true"
            ).strip().lower()
            in {"1", "true", "yes", "on"},
            aftermarket_hour_et=int(os.getenv("AFTERMARKET_HOUR_ET", "16")),
            aftermarket_minute_et=int(os.getenv("AFTERMARKET_MINUTE_ET", "30")),
            weekly_schedule_enabled=os.getenv(
                "WEEKLY_SCHEDULE_ENABLED", "true"
            ).strip().lower()
            in {"1", "true", "yes", "on"},
            weekly_hour_et=int(os.getenv("WEEKLY_HOUR_ET", "10")),
            weekly_minute_et=int(os.getenv("WEEKLY_MINUTE_ET", "0")),
            market_radar_enabled=os.getenv(
                "MARKET_RADAR_ENABLED", "true"
            ).strip().lower()
            in {"1", "true", "yes", "on"},
            market_radar_rss_enabled=os.getenv(
                "MARKET_RADAR_RSS_ENABLED", "true"
            ).strip().lower()
            in {"1", "true", "yes", "on"},
            db_path=PROJECT_ROOT / "data" / "hub.db",
            ideas_path=PROJECT_ROOT / "data" / "ideas.md",
        )
