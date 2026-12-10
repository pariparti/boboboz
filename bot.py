from decimal import Decimal, InvalidOperation
import html
import os
import sys
from datetime import datetime, timedelta, timezone
import requests

# --- تنظیمات اصلی ---
# آدرس کامل Request URL که از تب Headers برای price-history?range=24h کپی کردید
API_URL = "https://swap.dot0ne.online/api/dotone/v3/pool/0xa7b6dae73a339e33f2b583a2c71672f3dd279cac/price-history?range=24h"

# تنظیمات اختیاری: اگر تشخیص خودکار خطا داد، نام کلیدهای دقیق JSON را اینجا بنویسید
LIST_KEY = ""   # مثال: "data" یا "history" (اگر خود JSON مستقیماً لیست است، خالی بگذارید)
PRICE_KEY = ""  # مثال: "price" یا "close" یا "value"

SITE_URL = "https://swap.dot0ne.online/trade"
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHANNEL_ID = os.environ.get("TELEGRAM_CHANNEL_ID", "").strip()

COMMON_LIST_KEYS = ("data", "history", "prices", "points", "items", "result", "candles")
COMMON_TIME_KEYS = ("timestamp", "time", "t", "createdAt", "created_at", "date")
COMMON_PRICE_KEYS = ("price", "close", "value", "rate", "priceUsd", "price_usd", "y", "c")


def find_history_list(payload):
    """پیدا کردن لیست نقاط قیمت از داخل پاسخ JSON"""
    if isinstance(payload, list):
        return payload

    if isinstance(payload, dict):
        if LIST_KEY:
            if LIST_KEY in payload and isinstance(payload[LIST_KEY], list):
                return payload[LIST_KEY]
            raise KeyError(f"کلید لیست '{LIST_KEY}' در پاسخ API پیدا نشد.")

        # جستجو در کلیدهای رایج
        for key in COMMON_LIST_KEYS:
            value = payload.get(key)
            if isinstance(value, list) and value:
                return value
            if isinstance(value, dict):
                for sub_key in COMMON_LIST_KEYS:
                    if isinstance(value.get(sub_key), list) and value[sub_key]:
                        return value[sub_key]

        # جستجوی عمومی: اولین مقداری که لیست غیرخالی باشد
        for value in payload.values():
            if isinstance(value, list) and value:
                return value

    raise ValueError("هیچ لیست معتبری از تاریخچه قیمت در پاسخ API پیدا نشد.")


def get_latest_item(items):
    """انتخاب جدیدترین آیتم لیست (بر اساس زمان در صورت وجود، وگرنه آخرین عنصر)"""
    if not items:
        raise ValueError("لیست تاریخچه قیمت خالی است.")

    # حالت اول: آیتم‌ها دیکشنری هستند
    if all(isinstance(item, dict) for item in items):
        for ts_key in COMMON_TIME_KEYS:
            if all(ts_key in item and item[ts_key] is not None for item in items):
                # اطمینان از هم‌نوع بودن مقادیر زمان برای مقایسه بدون خطا
                if all(isinstance(item[ts_key], (int, float)) for item in items):
                    return max(items, key=lambda x: x[ts_key])
                if all(isinstance(item[ts_key], str) for item in items):
                    return max(items, key=lambda x: x[ts_key])
        return items[-1]

    # حالت دوم: آیتم‌ها لیست دو‌تایی مثل [timestamp, price] هستند
    if all(isinstance(item, list) and len(item) >= 2 for item in items):
        if all(isinstance(item[0], (int, float)) for item in items):
            return max(items, key=lambda x: x[0])
        return items[-1]

    return items[-1]


def extract_price_from_item(item):
    """استخراج مقدار عددی قیمت از آخرین آیتم"""
    if isinstance(item, (int, float, str)):
        return item

    if isinstance(item, list) and len(item) >= 2:
        return item[1]

    if isinstance(item, dict):
        if PRICE_KEY:
            if PRICE_KEY in item and item[PRICE_KEY] is not None:
                return item[PRICE_KEY]
            raise KeyError(f"کلید قیمت '{PRICE_KEY}' در آیتم پیدا نشد. کلیدهای موجود: {list(item.keys())}")

        for key in COMMON_PRICE_KEYS:
            if key in item and item[key] is not None:
                return item[key]

        raise KeyError(f"کلید قیمت به‌صورت خودکار تشخیص داده نشد. کلیدهای موجود: {list(item.keys())}")

    raise ValueError(f"ساختار آیتم قیمت ناشناخته است: {type(item).__name__}")


def format_price(raw_value) -> str:
    """فرمت‌دهی دقیق قیمت بدون نمایش علمی"""
    cleaned = str(raw_value).replace("$", "").replace(",", "").strip()
    try:
        dec = Decimal(cleaned).normalize()
        return f"{format(dec, 'f')} USDT"
    except InvalidOperation:
        return str(raw_value).strip()


def fetch_doto_price() -> str:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/125.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json",
        "Referer": SITE_URL,
    }

    response = requests.get(API_URL, headers=headers, timeout=15)
    response.raise_for_status()

    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError(f"پاسخ API فرمت JSON معتبر ندارد: {response.text[:200]}") from exc

    history_list = find_history_list(data)
    latest_item = get_latest_item(history_list)
    raw_price = extract_price_from_item(latest_item)
    return format_price(raw_price)


def send_telegram_message(price: str) -> None:
    iran_tz = timezone(timedelta(hours=3, minutes=30))
    now_str = datetime.now(iran_tz).strftime("%H:%M")
    safe_price = html.escape(price)

    message = (
        f"💎 <b>قیمت لحظه‌ای ارز DOTO</b>\n\n"
        f"💵 نرخ: <code>1 DOTO = {safe_price}</code>\n"
        f"🕒 ساعت: {now_str} (به وقت ایران)\n\n"
        f"🔗 <a href=\"{SITE_URL}\">مشاهده در صرافی</a>"
    )

    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHANNEL_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }

    response = requests.post(api_url, json=payload, timeout=15)
    if response.status_code != 200:
        raise RuntimeError(f"خطای تلگرام (کد {response.status_code}): {response.text}")


def main() -> None:
    if not BOT_TOKEN or not CHANNEL_ID:
        print("خطا: متغیرهای TELEGRAM_BOT_TOKEN یا TELEGRAM_CHANNEL_ID تنظیم نشده‌اند.")
        sys.exit(1)

    try:
        price = fetch_doto_price()
        print(f"آخرین قیمت استخراج‌شده: {price}")
        send_telegram_message(price)
        print("پیام با موفقیت در کانال ارسال شد.")
    except Exception as exc:
        print(f"خطا در اجرای ربات: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
