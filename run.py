from __future__ import annotations

import logging

from hub.config import Settings
from hub.lark_bot import PersonalHubBot


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    settings = Settings.load()
    bot = PersonalHubBot(settings)
    bot.start()


if __name__ == "__main__":
    main()
