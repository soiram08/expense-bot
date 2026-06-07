"""Configuration — reads from .env file."""

import os
from dotenv import load_dotenv

load_dotenv()


class Config:
    BOT_TOKEN: str = os.getenv("BOT_TOKEN", "")

    # Comma-separated Telegram user IDs in .env
    # e.g. ALLOWED_USER_IDS=123456789,987654321
    _ids = os.getenv("ALLOWED_USER_IDS", "")
    ALLOWED_USER_IDS: list[int] = [int(i.strip()) for i in _ids.split(",") if i.strip()]

    REPORT_HOUR: int = int(os.getenv("REPORT_HOUR", "21"))
    REPORT_MINUTE: int = int(os.getenv("REPORT_MINUTE", "0"))
