from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import html
import json
import os
import sys
import time
import requests

# --- تنظیمات اصلی ---
# آدرس کامل Request URL مربوط به transactions?pool=... را اینجا قرار دهید
TRANSACTIONS_API_URL = "https://swap.dot0ne.online/api/dotone/transactions?pool=0xa7b6dae73a339e33f2b583a2c71672f3dd279cac&limit=20"

# برای اجرا روی GitHub Actions مقدار False باشد
# برای اجرای لحظه‌ای روی کامپیوتر یا سرور (هر ۱۵ ثانیه) مقدار True بگذارید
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


def format_number(value, max_decimals: int = 4) -> str:
    if value is None or value == "":
        return "0"
    cleaned = str(value).replace(",", "").replace("$", "").strip()
    try:
        dec = Decimal(cleaned)
        formatted = f"{dec:,.{max_decimals}f}".rstrip("0").rstrip(".")
        return formatted if formatted not in ("", "-0") else "0"
    except InvalidOperation:
        return str(value).strip()


def format_price(value) -> str:
    if value is None or value == "":
        return "نامشخص"
    cleaned = str(value).replace(",", "").replace("$", "").strip()
    try:
        dec = Decimal(cleaned)
        formatted = f"{dec:.7f}".rstrip("0").rstrip(".")
        return formatted if formatted not in ("", "-0") else "0"
    except InvalidOperation:
        return str(value).strip()


def parse_site_time(raw_time) -> str:
    """تبدیل زمان دقیق تراکنش از API سایت به ساعت ایران"""
    if raw_time is None or raw_time == "":
        return datetime.now(IRAN_TZ).strftime("%H:%M:%S")

    try:
        # حالت عدد (Unix timestamp به ثانیه یا میلی‌ثانیه)
        if isinstance(raw_time, (int, float)) or str(raw_time).replace(".", "", 1).isdigit():
            ts = float(raw_time)
            if ts > 1e12:  # میلی‌ثانیه
                ts /= 1000.0
            dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(IRAN_TZ)
            return dt.strftime("%H:%M:%S")

        # حالت رشته‌ای (ISO 8601)
        iso_str = str(raw_time).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(IRAN_TZ).strftime("%H:%M:%S")
    except Exception:
        return str(raw_time)


def pick_first(d: dict, keys: tuple, default=None):
    for k in keys:
        if k in d and d[k] is not None and d[k] != "":
            return d[k]
    return default


def extract_symbol(token_field, fallback: str = "") -> str:
    if isinstance(token_field, dict):
        return str(pick_first(token_field, ("symbol", "name", "ticker"), fallback)).upper()
    if token_field:
        return str(token_field).upper()
    return fallback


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
    tx_id = pick_first(
        tx,
        ("id", "txHash", "tx_hash", "hash", "transactionHash", "signature"),
    )
    if tx_id is not None:
        return str(tx_id)
    # اگر فیلد شناسه نبود، از ترکیب زمان و کل آبجکت شناسه می‌سازیم
    return str(hash(json.dumps(tx, sort_keys=True, ensure_ascii=False)))


def is_swap_tx(tx: dict) -> bool:
    """فیلتر کردن مبادله‌ها (اگر نوع تراکنش مشخص شده باشد)"""
    tx_type = str(pick_first(tx, ("type", "action", "kind", "event"), "swap")).lower()
    if tx_type in ("swap", "trade", "buy", "sell", "مبادله", ""):
        return True
    return False


def build_message(tx: dict) -> str:
    tx_hash = str(pick_first(tx, ("txHash", "tx_hash", "hash", "transactionHash", "id"), ""))
    short_hash = f"{tx_hash[:6]}...{tx_hash[-4:]}" if len(tx_hash) > 12 else tx_hash

    raw_time = pick_first(
        tx,
        ("timestamp", "blockTimestamp", "time", "createdAt", "created_at", "date"),
    )
    tx_time_str = parse_site_time(raw_time)

    # استخراج مقدار و نام ارزهای ورودی و خروجی
    amount_in = pick_first(tx, ("amountIn", "amount_in", "sellAmount", "fromAmount", "inAmount"))
    amount_out = pick_first(tx, ("amountOut", "amount_out", "buyAmount", "toAmount", "outAmount"))
    token_in = extract_symbol(pick_first(tx, ("tokenIn", "token_in", "sellToken", "fromToken", "inToken")))
    token_out = extract_symbol(pick_first(tx, ("tokenOut", "token_out", "buyToken", "toToken", "outToken")))

    # حالت جایگزین (ساختار amount0 / amount1 استخرهای V3)
    if amount_in is None and amount_out is None:
        a0 = pick_first(tx, ("amount0", "amount0Formatted"))
        a1 = pick_first(tx, ("amount1", "amount1Formatted"))
        t0 = extract_symbol(pick_first(tx, ("token0", "token0Symbol")), "WDOTO")
        t1 = extract_symbol(pick_first(tx, ("token1", "token1Symbol")), "USDT")
        if a0 is not None and a1 is not None:
            try:
                d0, d1 = Decimal(str(a0)), Decimal(str(a1))
                if d0 < 0:
                    amount_out, token_out = abs(d0), t0
                    amount_in, token_in = abs(d1), t1
                else:
                    amount_in, token_in = abs(d0), t0
                    amount_out, token_out = abs(d1), t1
            except InvalidOperation:
                pass

    # استخراج یا محاسبه نرخ 1 DOTO به USDT
    rate = pick_first(tx, ("price", "rate", "executionPrice", "priceUsd", "dotoPrice"))
    if rate is None and amount_in is not None and amount_out is not None:
        try:
            d_in, d_out = Decimal(str(amount_in)), Decimal(str(amount_out))
            if "USDT" in token_in and "DOTO" in token_out and d_out > 0:
                rate = d_in / d_out
            elif "DOTO" in token_in and "USDT" in token_out and d_in > 0:
                rate = d_out / d_in
        except (InvalidOperation, ZeroDivisionError):
            rate = None

    # تشخیص خرید یا فروش DOTO
    if "DOTO" in token_out:
        header = "🟢 <b>خرید DOTO</b>"
    elif "DOTO" in token_in:
        header = "🔴 <b>فروش DOTO</b>"
    else:
        header = "🔄 <b>مبادله جدید در استخر DOTO/USDT</b>"

    lines = [header, ""]

    if amount_in is not None and amount_out is not None:
        lines.append(f"📤 فروش: <code>{html.escape(format_number(amount_in))} {html.escape(token_in)}</code>")
        lines.append(f"📥 خرید: <code>{html.escape(format_number(amount_out))} {html.escape(token_out)}</code>")
    else:
        # اگر ساختار کلیدها متفاوت بود، در لاگ چاپ می‌کنیم تا دقیقاً تنظیم شود
        print("ساختار تراکنش برای تنظیم کلیدها:", json.dumps(tx, ensure_ascii=False))
        raise KeyError("کلیدهای مقدار خرید/فروش در پاسخ API متفاوت است؛ ساختار بالا را بررسی کنید.")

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
        raise ValueError("لطفاً ابتدا آدرس کامل TRANSACTIONS_API_URL را از تب Network جایگزین کنید.")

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

    # در اولین اجرا فقط ۱ معامله آخر ارسال می‌شود تا کانال اسپم نشود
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

    # ارسال به ترتیب زمانی (قدیمی‌تر به جدیدتر) و حداکثر ۱۵ معامله در هر اجرا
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
