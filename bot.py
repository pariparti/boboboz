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
        iso_str = str(raw_time).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(IRAN_TZ).strftime("%H:%M:%S")
    except Exception:
        return str(raw_time)


def find_tx_list(payload) -> list:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("transactions", "data", "swaps", "items", "rows", "results", "list"):
            val = payload.get(key)
            if isinstance(val, list):
                return val
            if isinstance(val, dict):
                for sub in ("transactions", "data", "swaps", "items", "rows"):
                    if isinstance(val.get(sub), list):
                        return val[sub]
        for val in payload.values():
            if isinstance(val, list):
                return val
    raise ValueError("لیست تراکنش‌ها در پاسخ API پیدا نشد.")


def get_tx_id(tx: dict) -> str:
    tx_hash = tx.get("hash") or tx.get("txHash") or tx.get("id")
    if tx_hash:
        return str(tx_hash)
    return str(hash(json.dumps(tx, sort_keys=True, ensure_ascii=False)))


def is_swap_tx(tx: dict) -> bool:
    return str(tx.get("type", "")).lower() == "swap" and isinstance(tx.get("legs"), list)


def build_message(tx: dict) -> str:
    legs = tx.get("legs", [])
    sold_leg = next((leg for leg in legs if str(leg.get("side", "")).lower() == "sold"), None)
    bought_leg = next((leg for leg in legs if str(leg.get("side", "")).lower() == "bought"), None)

    if not sold_leg or not bought_leg:
        raise ValueError(f"ساختار legs ناقص است: {json.dumps(tx, ensure_ascii=False)}")

    sold_token_info = sold_leg.get("token") or {}
    bought_token_info = bought_leg.get("token") or {}

    sold_symbol = clean_symbol(sold_token_info.get("symbol", ""))
    bought_symbol = clean_symbol(bought_token_info.get("symbol", ""))

    sold_decimals = int(sold_token_info.get("decimals", 18))
    bought_decimals = int(bought_token_info.get("decimals", 18))

    try:
        sold_amount = from_raw_amount(sold_leg.get("amount", "0"), sold_decimals)
        bought_amount = from_raw_amount(bought_leg.get("amount", "0"), bought_decimals)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"خطا در تبدیل مقدار عددی تراکنش: {exc}") from exc

    # محاسبه نرخ دقیق 1 DOTO بر حسب USDT
    rate = None
    if "USDT" in sold_symbol and "DOTO" in bought_symbol and bought_amount > 0:
        rate = sold_amount / bought_amount
    elif "DOTO" in sold_symbol and "USDT" in bought_symbol and sold_amount > 0:
        rate = bought_amount / sold_amount

    # تشخیص نوع معامله
    if "DOTO" in bought_symbol:
        header = "🟢 <b>خرید DOTO</b>"
    elif "DOTO" in sold_symbol:
        header = "🔴 <b>فروش DOTO</b>"
    else:
        header = "🔄 <b>مبادله جدید در استخر DOTO/USDT</b>"

    tx_time_str = parse_site_time(tx.get("timestamp"))
    tx_hash = str(tx.get("hash", ""))
    short_hash = f"{tx_hash[:6]}...{tx_hash[-4:]}" if len(tx_hash) > 12 else tx_hash

    lines = [
        header,
        "",
        f"📤 فروش: <code>{html.escape(format_amount(sold_amount))} {html.escape(sold_symbol)}</code>",
        f"📥 خرید: <code>{html.escape(format_amount(bought_amount))} {html.escape(bought_symbol)}</code>",
    ]

    if rate is not None:
        lines.append(f"💵 نرخ: <code>1 DOTO = {html.escape(format_price(rate))} USDT</code>")

    lines.append(f"🕒 زمان معامله: {html.escape(tx_time_str)} (ایران)")

    if short_hash:
        lines.append(f"🧾 تراکنش: <code>{html.escape(short_hash)}</code>")

    lines.append(f"\n🔗 <a href=\"{SITE_URL}\">مشاهده در صرافی</a>")
    return "\n".join(lines)


def send_telegram_message(text: str) -> None:
    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHANNEL_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    response = requests.post(api_url, json=payload, timeout=15)
    if response.status_code != 200:
        raise RuntimeError(f"خطای تلگرام (کد {response.status_code}): {response.text}")


def check_and_send_new_trades() -> None:
    if "0xa7b6dae7..." in TRANSACTIONS_API_URL:
        raise ValueError("لطفاً آدرس کامل TRANSACTIONS_API_URL را جایگزین کنید.")

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/125.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json",
        "Referer": SITE_URL,
    }

    response = requests.get(TRANSACTIONS_API_URL, headers=headers, timeout=15)
    response.raise_for_status()
    data = response.json()

    all_txs = [tx for tx in find_tx_list(data) if isinstance(tx, dict) and is_swap_tx(tx)]
    if not all_txs:
        print("هیچ مبادله‌ای در پاسخ API یافت نشد.")
        return

    last_tx_id = load_last_tx_id()

    # در اولین اجرا فقط آخرین معامله ارسال می‌شود تا کانال شلوغ نشود
    if not last_tx_id:
        new_txs = [all_txs[0]]
    else:
        new_txs = []
        for tx in all_txs:
            if get_tx_id(tx) == last_tx_id:
                break
            new_txs.append(tx)

    if not new_txs:
        print("معامله جدیدی ثبت نشده است.")
        return

    # ارسال از قدیمی‌تر به جدیدتر (حداکثر ۱۵ معامله در هر اجرا)
    new_txs = list(reversed(new_txs[:15]))

    for tx in new_txs:
        msg = build_message(tx)
        send_telegram_message(msg)
        save_last_tx_id(get_tx_id(tx))
        print(f"معامله ارسال شد: {get_tx_id(tx)}")
        time.sleep(1)


def main() -> None:
    if not BOT_TOKEN or not CHANNEL_ID:
        print("خطا: متغیرهای TELEGRAM_BOT_TOKEN یا TELEGRAM_CHANNEL_ID تنظیم نشده‌اند.")
        sys.exit(1)

    if LIVE_LOOP:
        print(f"حالت لحظه‌ای فعال است (بررسی هر {POLL_INTERVAL_SECONDS} ثانیه)...")
        while True:
            try:
                check_and_send_new_trades()
            except Exception as exc:
                print(f"خطا: {exc}")
            time.sleep(POLL_INTERVAL_SECONDS)
    else:
        try:
            check_and_send_new_trades()
        except Exception as exc:
            print(f"خطا در اجرای ربات: {exc}")
            sys.exit(1)


if __name__ == "__main__":
    main()
