import os
import re
import sys
from datetime import datetime, timedelta, timezone
import requests
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

URL = "https://swap.dot0ne.online/trade"

# اگر استخراج خودکار قیمت دقیق نبود، CSS Selector قیمت را از Inspect مرورگر کپی و اینجا بگذارید
# مثال: PRICE_SELECTOR = "div.price-value"
PRICE_SELECTOR = ""

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHANNEL_ID = os.environ.get("TELEGRAM_CHANNEL_ID", "").strip()


def fetch_doto_price() -> str:
    """باز کردن صفحه با مرورگر بدون رابط گرافیکی و استخراج قیمت"""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/125.0.0.0 Safari/537.36"
            )
        )
        page = context.new_page()

        try:
            # استفاده از domcontentloaded برای جلوگیری از گیر کردن روی WebSocket
            page.goto(URL, wait_until="domcontentloaded", timeout=45000)

            if PRICE_SELECTOR:
                page.wait_for_selector(PRICE_SELECTOR, timeout=20000)
                price_text = page.locator(PRICE_SELECTOR).first.inner_text().strip()
                if price_text:
                    return price_text
            else:
                # صبر برای لود شدن داده‌های جاوااسکریپت قیمت
                page.wait_for_timeout(7000)
                body_text = page.inner_text("body")

                # جستجوی الگوی قیمت دلاری (مثلاً $0.0123 یا $1.25)
                match = re.search(r"\$\s*\d+(?:,\d{3})*(?:\.\d+)?", body_text)
                if match:
                    return match.group(0).replace(" ", "")

                # جستجوی الگوی عددی نزدیک به USDT یا DOTO
                match_alt = re.search(
                    r"(?:DOTO|USDT)[^\d]{0,15}(\d+(?:,\d{3})*(?:\.\d+)?)",
                    body_text,
                    re.IGNORECASE,
                )
                if match_alt:
                    return f"${match_alt.group(1)}"

            raise ValueError(
                "قیمت در صفحه پیدا نشد. لطفاً متغیر PRICE_SELECTOR را از Inspect مرورگر مقداردهی کنید."
            )

        except PlaywrightTimeoutError as e:
            raise RuntimeError(f"زمان باز شدن سایت تمام شد: {e}") from e
        finally:
            browser.close()


def send_telegram_message(price: str) -> None:
    """ارسال پیام قیمت به کانال تلگرام"""
    iran_tz = timezone(timedelta(hours=3, minutes=30))
    now_str = datetime.now(iran_tz).strftime("%H:%M")

    message = (
        f"💎 <b>قیمت لحظه‌ای ارز DOTO</b>\n\n"
        f"💵 قیمت: <code>{price}</code>\n"
        f"🕒 ساعت: {now_str} (به وقت ایران)\n\n"
        f"🔗 <a href=\"{URL}\">مشاهده در صرافی</a>"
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
        raise RuntimeError(
            f"خطای تلگرام (کد {response.status_code}): {response.text}"
        )


def main() -> None:
    if not BOT_TOKEN or not CHANNEL_ID:
        print("خطا: متغیرهای TELEGRAM_BOT_TOKEN یا TELEGRAM_CHANNEL_ID تنظیم نشده‌اند.")
        sys.exit(1)

    try:
        price = fetch_doto_price()
        print(f"قیمت استخراج‌شده: {price}")
        send_telegram_message(price)
        print("پیام با موفقیت در کانال ارسال شد.")
    except Exception as exc:
        print(f"خطا در اجرای ربات: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
