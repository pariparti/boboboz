from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import html
import json
import os
import sys
import time
import requests

# --- تنظیمات اصلی ---
# آدرس واقعی transactions?pool=... خودتان را اینجا بگذارید
TRANSACTIONS_API_URL = "https://swap.dot0ne.online/api/dotone/transactions?pool=0xa7b6dae73a339e33f2b583a2c71672f3dd279cac&limit=20"

# برای GitHub Actions روی False بماند؛ برای اجرای لحظه‌ای روی کامپیوتر/سرور True بگذارید
LIVE_LOOP = False
POLL_INTERVAL_SECONDS = 15

SITE_URL = "https://swap.dot0ne.online/trade"
STATE_FILE = "last_tx.txt"
IRAN_TZ = timezone(timedelta(hours=3, minutes=30))

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHANNEL_ID = os.environ.get("TELEGRAM_CHANNEL_ID", "").strip()


def load_last_tx_id() -> str:
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    return ""


def save_last_tx_id(tx_id: str) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        f.write(str(tx_id).strip())


def from_raw_amount(raw_amount, decimals: int = 18) -> Decimal:
    """تبدیل مقدار خام بلاکچینی به عدد واقعی با استفاده از decimals"""
    dec_raw = Decimal(str(raw_amount).strip())
    divisor = Decimal(10) ** int(decimals)
    return dec_raw / divisor


def format_amount(value: Decimal, max_decimals: int = 4) -> str:
    formatted = f"{value:,.{max_decimals}f}".rstrip("0").rstrip(".")
    return formatted if formatted not in ("", "-0") else "0"


def format_price(value: Decimal) -> str:
    formatted = f"{value:.7f}".rstrip("0").rstrip(".")
    return formatted if formatted not in ("", "-0") else "0"


def clean_symbol(symbol: str) -> str:
    sym = str(symbol or "").upper().strip()
    return "USDT" if sym == "WUSDT" else sym


def parse_site_time(raw_time) -> str:
    """تبدیل زمان UTC سایت (ISO 8601) به ساعت دقیق ایران"""
    if not raw_time:
        return datetime.now(IRAN_TZ).strftime("%H:%M:%S")
    try:
        iso_str =
