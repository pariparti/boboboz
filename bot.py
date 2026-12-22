from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import html
import json
import os
import sys
import time
import requests

# --- تنظیمات اصلی ---
# ۱. آدرس واقعی price-history?range=24h خودتان را اینجا جایگزین کنید
PRICE_HISTORY_API_URL = "https://swap.dot0ne.online/api/dotone/v3/pool/0xa7b6dae73a339e33f2b583a2c71672f3dd279cac/price-history?range=24h"

# ۲. اختیاری: آدرس واقعی transactions?pool=... را اینجا بگذارید
TRANSACTIONS_API_URL = ""

# 1 یعنی در هر نوبت ۵ دقیقه‌ای cron-job.org فقط یک پیام بفرستد
RUN_CYCLES = 5
INTERVAL_SECONDS = 60

# اگر True باشد، وقتی قیمت تغییری نکرده باشد پست تکراری ارسال نمی‌شود
SKIP_IF_UNCHANGED = False

SITE_URL = "https://swap.dot0ne.online/trade"
SWAP_BUTTON_URL = "https://dottone.org"
STATE_FILE = "last_price.json"
IRAN_TZ = timezone(timedelta(hours=3, minutes=30))
LRM = "\u200e"  # کاراکتر چپ‌به‌راست برای اعداد و متن انگلیسی
RLM = "\u200f"  # کاراکتر راست‌به‌چپ برای جلوگیری از برعکس شدن متن فارسی

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHANNEL_ID = os.environ.get("TELEGRAM_CHANNEL_ID", "").strip()

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Referer": SITE_URL,
}

COMMON_LIST_KEYS = ("data", "history", "prices", "points", "candles", "items", "series", "result")
COMMON_TIME_KEYS = ("timestamp", "time", "t", "createdAt", "created_at", "date")
COMMON_PRICE_KEYS = ("price", "close", "value", "rate", "priceUsd", "price_usd", "y", "c", "p")


def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def save_state(price: Decimal, ts: float, usdt_irr=None) -> None:
    payload = {"price": format(price, "f"), "timestamp": ts}
    if usdt_irr is not None and usdt_irr > 0:
        payload["usdt_irr"] = format(usdt_irr, "f")
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f)


def to_decimal(value) -> Decimal:
    cleaned = str(value).replace("$", "").replace(",", "").strip()
    return Decimal(cleaned)


def format_price(value: Decimal, decimals: int = 6) -> str:
    formatted = f"{value:.{decimals}f}".rstrip("0").rstrip(".")
    return formatted if formatted not in ("", "-0") else "0"


def parse_epoch(raw_time) -> float:
    if raw_time is None or raw_time == "" or isinstance(raw_time, bool):
        return 0.0
    try:
        if isinstance(raw_time, (int, float)) or str(raw_time).replace(".", "", 1).isdigit():
            ts = float(raw_time)
            return ts / 1000.0 if ts > 1e12 else ts
        iso_str = str(raw_time).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def find_list_in_json(payload) -> list:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in COMMON_LIST_KEYS:
            val = payload.get(key)
            if isinstance(val, list) and val:
                return val
            if isinstance(val, dict):
                for sub in COMMON_LIST_KEYS:
                    if isinstance(val.get(sub), list) and val[sub]:
                        return val[sub]
        for val in payload.values():
            if isinstance(val, list) and val:
                return val
    raise ValueError("لیست نقاط نمودار در پاسخ API پیدا نشد.")


def fetch_chart_points() -> list:
    if not PRICE_HISTORY_API_URL.strip():
        raise ValueError("متغیر PRICE_HISTORY_API_URL خالی است.")

    response = requests.get(PRICE_HISTORY_API_URL, headers=HEADERS, timeout=15)
    response.raise_for_status()

    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError(f"پاسخ API نمودار فرمت JSON معتبر ندارد: {response.text[:200]}") from exc

    raw_items = find_list_in_json(data)
    points = []

    for idx, item in enumerate(raw_items):
        ts = 0.0
        raw_price = None

        if isinstance(item, dict):
            for tk in COMMON_TIME_KEYS:
                if item.get(tk) is not None:
                    parsed_ts = parse_epoch(item[tk])
                    if parsed_ts > 0:
                        ts = parsed_ts
                    break
            for pk in COMMON_PRICE_KEYS:
                if item.get(pk) is not None:
                    raw_price = item[pk]
                    break
        elif isinstance(item, list) and len(item) >= 2:
            parsed_ts = parse_epoch(item[0])
            if parsed_ts > 0:
                ts = parsed_ts
            raw_price = item[1]

        if raw_price is not None:
            try:
                price_dec = to_decimal(raw_price)
                if price_dec > 0:
                    points.append((ts, idx, price_dec))
            except InvalidOperation:
                continue

    if not points:
        sample = json.dumps(raw_items[0], ensure_ascii=False) if raw_items else "خالی"
        raise ValueError(f"کلید قیمت در نمودار تشخیص داده نشد. نمونه آیتم: {sample}")

    if all(p[0] > 1_000_000_000 for p in points):
        points.sort(key=lambda x: x[0])
    else:
        points.sort(key=lambda x: x[1])

    return [(p[0], p[2]) for p in points]


def fetch_latest_swap_price():
    if not TRANSACTIONS_API_URL.strip() or "0xa7b6dae7..." in TRANSACTIONS_API_URL:
        return None
    try:
        response = requests.get(TRANSACTIONS_API_URL, headers=HEADERS, timeout=10)
        response.raise_for_status()
        data = response.json()
        txs = find_list_in_json(data)

        for tx in txs:
            if not isinstance(tx, dict):
                continue
            if str(tx.get("type", "")).lower() != "swap" or not isinstance(tx.get("legs"), list):
                continue

            sold = next((l for l in tx["legs"] if str(l.get("side", "")).lower() == "sold"), None)
            bought = next((l for l in tx["legs"] if str(l.get("side", "")).lower() == "bought"), None)
            if not sold or not bought:
                continue

            s_tok = sold.get("token") or {}
            b_tok = bought.get("token") or {}
            s_sym = str(s_tok.get("symbol", "")).upper()
            b_sym = str(b_tok.get("symbol", "")).upper()

            s_dec = int(s_tok.get("decimals") if s_tok.get("decimals") is not None else 18)
            b_dec = int(b_tok.get("decimals") if b_tok.get("decimals") is not None else 18)

            s_amt = Decimal(str(sold.get("amount", "0"))) / (Decimal(10) ** s_dec)
            b_amt = Decimal(str(bought.get("amount", "0"))) / (Decimal(10) ** b_dec)

            rate = None
            if "USDT" in s_sym and "DOTO" in b_sym and b_amt > 0:
                rate = s_amt / b_amt
            elif "DOTO" in s_sym and "USDT" in b_sym and s_amt > 0:
                rate = b_amt / s_amt

            if rate is not None and rate > 0:
                return parse_epoch(tx.get("timestamp")), rate
    except Exception as exc:
        print(f"هشدار (عدم دریافت آخرین معامله، استفاده از نمودار): {exc}")
    return None


def fetch_usdt_irr_rate(fallback_rate=None):
    """دریافت نرخ لحظه‌ای تتر به ریال از چند منبع پشتیبان"""
    api_headers = {"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"}

    # ۱. نوبیتکس (آمار بازار - واحد: ریال)
    try:
        r = requests.get(
            "https://api.nobitex.ir/market/stats?srcCurrency=usdt&dstCurrency=rls",
            headers=api_headers,
            timeout=8,
        )
        if r.status_code == 200:
            latest = r.json().get("stats", {}).get("usdt-rls", {}).get("latest")
            if latest:
                rate = to_decimal(latest)
                if rate >= Decimal("100000"):
                    return rate
    except Exception:
        pass

    # ۲. نوبیتکس (اردربوک v3 - واحد: ریال)
    try:
        r = requests.get(
            "https://api.nobitex.ir/v3/orderbook/USDTIRT",
            headers=api_headers,
            timeout=8,
        )
        if r.status_code == 200:
            latest = r.json().get("lastTradePrice")
            if latest:
                rate = to_decimal(latest)
                if rate >= Decimal("100000"):
                    return rate
    except Exception:
        pass

    # ۳. تترلند (واحد: تومان -> ضرب در ۱۰ برای ریال)
    try:
        r = requests.get(
            "https://api.tetherland.com/currencies",
            headers=api_headers,
            timeout=8,
        )
        if r.status_code == 200:
            toman = r.json().get("data", {}).get("currencies", {}).get("USDT", {}).get("price")
            if toman:
                rate = to_decimal(toman) * Decimal("10")
                if rate >= Decimal("100000"):
                    return rate
    except Exception:
        pass

    # ۴. والکس (واحد: تومان -> ضرب در ۱۰ برای ریال)
    try:
        r = requests.get(
            "https://api.wallex.ir/v1/markets",
            headers=api_headers,
            timeout=8,
        )
        if r.status_code == 200:
            toman = (
                r.json()
                .get("result", {})
                .get("symbols", {})
                .get("USDTTMN", {})
                .get("stats", {})
                .get("lastPrice")
            )
            if toman:
                rate = to_decimal(toman) * Decimal("10")
                if rate >= Decimal("100000"):
                    return rate
    except Exception:
        pass

    print("هشدار: دریافت نرخ لحظه‌ای تتر ناموفق بود؛ استفاده از آخرین نرخ ذخیره‌شده.")
    return fallback_rate


def analyze_and_build_message(points: list, live_price: Decimal, prev_price, usdt_irr) -> str:
    first_24h_price = points[0][1]
    change_24h = Decimal("0.00")
    if first_24h_price > 0:
        raw_change = ((live_price - first_24h_price) / first_24h_price) * Decimal("100")
        change_24h = raw_change.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if change_24h == Decimal("0.00"):
            change_24h = Decimal("0.00")

    ref_price = prev_price if prev_price is not None else (points[-2][1] if len(points) >= 2 else first_24h_price)

    if live_price > ref_price:
        dot_icon = "🟢"
    elif live_price < ref_price:
        dot_icon = "🔴"
    else:
        short_ref = points[-5][1] if len(points) >= 5 else first_24h_price
        if live_price > short_ref:
            dot_icon = "🟢"
        elif live_price < short_ref:
            dot_icon = "🔴"
        else:
            dot_icon = "⚪️"

    if change_24h > 0:
        trend_icon = "📈"
        sign = "+"
    elif change_24h < 0:
        trend_icon = "📉"
        sign = ""
    else:
        trend_icon = "➖"
        sign = ""

    pct_str = f"{sign}{change_24h:.2f}%"
    price_str = f"${format_price(live_price, decimals=6)}"
    now_str = datetime.now(IRAN_TZ).strftime("%H:%M")

    # خط اول: انگلیسی و کاملاً چپ‌به‌راست
    line_usd = (
        f"{LRM}{dot_icon} <b>DOTO</b>  "
        f"<code>{html.escape(price_str)}</code>  |  "
        f"{trend_icon} <code>{html.escape(pct_str)}</code>  |  "
        f"⏱ <code>{now_str}</code>"
    )

    # خط دوم: فارسی در کادر نقل‌قول تلگرام، کاملاً راست‌به‌چپ و بدون برعکس شدن عدد
    if usdt_irr is not None and usdt_irr > 0:
        doto_irr = (live_price * usdt_irr).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        irr_str = f"{int(doto_irr):,}"
        line_irr = (
            f"<blockquote>{RLM}🇮🇷 <b>قیمت به ریال:</b> "
            f"{LRM}<code>{html.escape(irr_str)}</code>{LRM} ریال</blockquote>"
        )
        return f"{line_usd}\n{line_irr}"

    return line_usd


def send_telegram_message(text: str) -> None:
    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHANNEL_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "reply_markup": {
            "inline_keyboard": [
                [{"text": "⚡ Swap", "url": SWAP_BUTTON_URL}]
            ]
        },
    }
    response = requests.post(api_url, json=payload, timeout=15)
    if response.status_code != 200:
        raise RuntimeError(f"خطای تلگرام (کد {response.status_code}): {response.text}")


def run_once(prev_price, cached_usdt_irr):
    points = fetch_chart_points()
    latest_ts, live_price = points[-1]

    swap_info = fetch_latest_swap_price()
    if swap_info and swap_info[0] >= latest_ts:
        latest_ts, live_price = swap_info

    if SKIP_IF_UNCHANGED and prev_price is not None and live_price == prev_price:
        print(f"قیمت تغییری نکرده است (${format_price(live_price)}). رد شد.")
        return prev_price, cached_usdt_irr

    usdt_irr = fetch_usdt_irr_rate(fallback_rate=cached_usdt_irr)
    message = analyze_and_build_message(points, live_price, prev_price, usdt_irr)
    send_telegram_message(message)
    save_state(live_price, latest_ts, usdt_irr)
    print(f"پیام با موفقیت ارسال شد: ${format_price(live_price)} | USDT/IRR: {usdt_irr}")
    return live_price, usdt_irr


def main() -> None:
    if not BOT_TOKEN or not CHANNEL_ID:
        print("خطا: متغیرهای TELEGRAM_BOT_TOKEN یا TELEGRAM_CHANNEL_ID تنظیم نشده‌اند.")
        sys.exit(1)

    state = load_state()
    prev_price = None
    cached_usdt_irr = None

    if state.get("price"):
        try:
            prev_price = to_decimal(state["price"])
        except InvalidOperation:
            prev_price = None

    if state.get("usdt_irr"):
        try:
            cached_usdt_irr = to_decimal(state["usdt_irr"])
        except InvalidOperation:
            cached_usdt_irr = None

    cycle = 0
    any_success = False

    while RUN_CYCLES == 0 or cycle < RUN_CYCLES:
        cycle += 1
        started = time.monotonic()

        try:
            prev_price, cached_usdt_irr = run_once(prev_price, cached_usdt_irr)
            any_success = True
        except Exception as exc:
            print(f"[دور {cycle}] خطا: {exc}")

        if RUN_CYCLES == 0 or cycle < RUN_CYCLES:
            elapsed = time.monotonic() - started
            sleep_for = max(1.0, INTERVAL_SECONDS - elapsed)
            time.sleep(sleep_for)

    if not any_success:
        sys.exit(1)


if __name__ == "__main__":
    main()
