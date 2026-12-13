from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import html
import io
import json
import os
import sys
import time

import matplotlib
matplotlib.use("Agg")  # جلوگیری از خطای نبود رابط گرافیکی در سرور گیت‌هاب
import matplotlib.pyplot as plt
import requests

# --- تنظیمات اصلی ---
# ۱. آدرس واقعی price-history?range=24h خودتان را اینجا جایگزین کنید
PRICE_HISTORY_API_URL = "https://swap.dot0ne.online/api/dotone/v3/pool/0xa7b6dae73a339e33f2b583a2c71672f3dd279cac/price-history?range=24h"

# ۲. اختیاری: آدرس واقعی transactions?pool=... را اینجا بگذارید
TRANSACTIONS_API_URL = ""

# تعداد دفعات اجرا در هر نوبت ۵ دقیقه‌ای گیت‌هاب
# اگر می‌خواهید هر ۵ دقیقه فقط ۱ پست عکس‌دار بگذارد (کانال شلوغ نشود) این عدد را 1 بگذارید
# اگر می‌خواهید هر ۱ دقیقه بگذارد، همان 5 بماند
RUN_CYCLES = 1
INTERVAL_SECONDS = 60

# اگر True باشد، وقتی قیمت تغییری نکرده باشد پست تکراری ارسال نمی‌شود
SKIP_IF_UNCHANGED = False

SITE_URL = "https://swap.dot0ne.online/trade"
STATE_FILE = "last_price.json"
LRM = "\u200e"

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


def save_state(price: Decimal, ts: float) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"price": format(price, "f"), "timestamp": ts}, f)


def to_decimal(value) -> Decimal:
    cleaned = str(value).replace("$", "").replace(",", "").strip()
    return Decimal(cleaned)


def format_price(value: Decimal, decimals: int = 8) -> str:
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


def generate_chart_image(points: list) -> io.BytesIO:
    """رسم تصویر نمودار تیره با خط طلایی مشابه نمونه"""
    bg_color = "#0C0B08"
    line_color = "#E6B84C"
    grid_color = "#262218"
    text_color = "#A39578"

    ys = [float(p[1]) for p in points]
    raw_ts = [p[0] for p in points]
    use_time_axis = len(points) >= 2 and all(t > 1_000_000_000 for t in raw_ts) and raw_ts[-1] > raw_ts[0]

    if len(ys) == 1:
        xs = [0.0, 1.0]
        ys = [ys[0], ys[0]]
        use_time_axis = False
    elif use_time_axis:
        xs = raw_ts
    else:
        xs = [float(i) for i in range(len(ys))]

    y_min = min(ys)
    y_max = max(ys)
    if y_max == y_min:
        pad = max(y_min * 0.002, 1e-7)
    else:
        pad = (y_max - y_min) * 0.12

    y_low = max(0.0, y_min - pad)
    y_high = y_max + pad

    fig, ax = plt.subplots(figsize=(8.0, 4.2), dpi=150)
    try:
        fig.patch.set_facecolor(bg_color)
        ax.set_facecolor(bg_color)

        # خط اصلی و سایه زیر نمودار
        ax.plot(xs, ys, color=line_color, linewidth=2.0, zorder=3)
        ax.fill_between(xs, ys, y_low, color=line_color, alpha=0.14, zorder=2)

        # نقطه نورانی انتهای نمودار (قیمت لحظه‌ای)
        ax.scatter([xs[-1]], [ys[-1]], color=line_color, alpha=0.32, s=130, zorder=4)
        ax.scatter([xs[-1]], [ys[-1]], color="#FFF0B3", s=38, zorder=5)

        # عنوان بالای نمودار
        ax.text(
            0.0,
            1.04,
            "DOTO PRICE USD",
            transform=ax.transAxes,
            color="#C4B494",
            fontsize=11,
            fontweight="bold",
            ha="left",
            va="bottom",
        )

        # خطوط راهنمای افقی و ۵ برچسب قیمت روی محور عمودی
        y_ticks = [y_low + i * (y_high - y_low) / 4.0 for i in range(5)]
        ax.set_ylim(y_low, y_high)
        ax.set_yticks(y_ticks)
        ax.set_yticklabels([f"{val:.8f}" for val in y_ticks], color=text_color, fontsize=8.5)
        ax.yaxis.grid(True, color=grid_color, linestyle="-", linewidth=0.8, zorder=1)
        ax.xaxis.grid(False)

        # محور افقی (۴ زمان UTC مشابه نمونه)
        x_span = xs[-1] - xs[0]
        ax.set_xlim(xs[0] - x_span * 0.01, xs[-1] + x_span * 0.02)

        if use_time_axis:
            x_ticks = [xs[0] + i * x_span / 3.0 for i in range(4)]
            x_labels = [
                datetime.fromtimestamp(t, tz=timezone.utc).strftime("%m/%d %H:%M")
                for t in x_ticks
            ]
            ax.set_xticks(x_ticks)
            ax.set_xticklabels(x_labels, color=text_color, fontsize=8.5)
            ax.text(
                0.99,
                -0.15,
                "UTC",
                transform=ax.transAxes,
                color=text_color,
                fontsize=8,
                ha="right",
                va="top",
            )
        else:
            ax.set_xticks([])

        # حذف کادرهای اضافی دور نمودار
        for spine in ax.spines.values():
            spine.set_visible(False)

        ax.tick_params(axis="both", length=0, pad=8)
        fig.subplots_adjust(left=0.17, right=0.96, top=0.88, bottom=0.16)

        buf = io.BytesIO()
        fig.savefig(buf, format="png", facecolor=bg_color)
        buf.seek(0)
        return buf
    finally:
        plt.close(fig)


def build_caption(points: list, live_price: Decimal) -> str:
    """ساخت کپشن حرفه‌ای مطابق نمونه (بدون Market Cap، Low و High)"""
    first_24h_price = points[0][1]
    change_24h = Decimal("0.00")
    if first_24h_price > 0:
        raw_change = ((live_price - first_24h_price) / first_24h_price) * Decimal("100")
        change_24h = raw_change.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if change_24h == Decimal("0.00"):
            change_24h = Decimal("0.00")

    if change_24h > 0:
        trend_icon = "📈"
        dot_icon = "🟢"
        sign = "+"
    elif change_24h < 0:
        trend_icon = "📉"
        dot_icon = "🔴"
        sign = ""
    else:
        trend_icon = "➖"
        dot_icon = "⚪️"
        sign = ""

    price_str = f"${format_price(live_price, decimals=8)}"
    pct_str = f"{sign}{change_24h:.2f}%"
    safe_url = html.escape(SITE_URL, quote=True)

    return (
        f"{LRM}💠 <b>DOTO</b>\n\n"
        f"{LRM}💲 <b>Price:</b> <code>{html.escape(price_str)}</code>\n"
        f"{LRM}🌐 <b>DEX:</b> <a href=\"{safe_url}\">DotOne Swap</a>\n"
        f"{LRM}{trend_icon} <b>24h Change:</b> <code>{html.escape(pct_str)}</code> {dot_icon}"
    )


def send_telegram_photo(image_buf: io.BytesIO, caption: str) -> None:
    """ارسال عکس نمودار + کپشن + دکمه شیشه‌ای Swap"""
    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
    reply_markup = {
        "inline_keyboard": [
            [{"text": "⚡ Swap", "url": SITE_URL}]
        ]
    }
    data = {
        "chat_id": CHANNEL_ID,
        "caption": caption,
        "parse_mode": "HTML",
        "reply_markup": json.dumps(reply_markup),
    }
    files = {
        "photo": ("doto_chart.png", image_buf, "image/png"),
    }

    response = requests.post(api_url, data=data, files=files, timeout=25)
    if response.status_code != 200:
        raise RuntimeError(f"خطای تلگرام (کد {response.status_code}): {response.text}")


def run_once(prev_price):
    points = fetch_chart_points()
    latest_ts, live_price = points[-1]

    swap_info = fetch_latest_swap_price()
    if swap_info and swap_info[0] >= latest_ts:
        latest_ts, live_price = swap_info
        points = points + [(latest_ts, live_price)]

    if SKIP_IF_UNCHANGED and prev_price is not None and live_price == prev_price:
        print(f"قیمت تغییری نکرده است (${format_price(live_price)}). رد شد.")
        return prev_price

    caption = build_caption(points, live_price)
    chart_buf = generate_chart_image(points)
    send_telegram_photo(chart_buf, caption)
    save_state(live_price, latest_ts)
    print(f"پست عکس‌دار با موفقیت ارسال شد: ${format_price(live_price)}")
    return live_price


def main() -> None:
    if not BOT_TOKEN or not CHANNEL_ID:
        print("خطا: متغیرهای TELEGRAM_BOT_TOKEN یا TELEGRAM_CHANNEL_ID تنظیم نشده‌اند.")
        sys.exit(1)

    state = load_state()
    prev_price = None
    if state.get("price"):
        try:
            prev_price = to_decimal(state["price"])
        except InvalidOperation:
            prev_price = None

    cycle = 0
    any_success = False

    while RUN_CYCLES == 0 or cycle < RUN_CYCLES:
        cycle += 1
        started = time.monotonic()

        try:
            prev_price = run_once(prev_price)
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
