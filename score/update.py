"""يفرز أسهم S&P 500 بدرجة من 100 ويكتب النتائج في score/out. يشغّله .github/workflows/score.yml

python score/update.py [results.json السابق]

قبل الافتتاح: الدرجة من آخر إغلاق، ومعها سعر ما قبل الافتتاح.
وقت السوق:   الدرجة بالسعر الحالي، وحجم اليوم مقدّر لنهاية الجلسة عشان شرط السيولة يكون عادل.
بعد الإغلاق: الدرجة النهائية.
"""
import csv
import io
import json
import math
import os
import re
import sys
import time
import urllib.request
from datetime import date, datetime, time as clock, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

import backtest
from strategy import MIN_BARS, RULES, STOP_ATR, TARGET_ATR, add_indicators, decide

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
LIST_URL = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
NEW_YORK = ZoneInfo("America/New_York")
SYMBOL = re.compile(r"^[A-Z][A-Z0-9-]{0,9}$")
COLUMNS = ["Open", "High", "Low", "Close", "Volume"]
CHART_BARS = 252
LEAD = 40      # الجدولة أبكر من الموعد بـ 40 دقيقة لأن GitHub يتأخر، والسكربت ينتظر الباقي
ENOUGH = 0.7   # إذا وصل أقل من 70% من الأسهم نخلي النتائج السابقة


def parse_list(text: str) -> dict[str, tuple[str, str]]:
    found = {}
    for row in csv.DictReader(io.StringIO(text)):
        symbol = (row.get("Symbol") or "").strip().upper().replace(".", "-")
        if SYMBOL.match(symbol):
            found[symbol] = ((row.get("Security") or "").strip()[:60], (row.get("GICS Sector") or "").strip())
    return found


def universe() -> dict[str, tuple[str, str]]:
    """قائمة S&P 500 المحدّثة، وإذا ما وصلت نستخدم النسخة المحفوظة."""
    try:
        with urllib.request.urlopen(LIST_URL, timeout=30) as r:
            found = parse_list(r.read().decode("utf-8"))
        if 480 <= len(found) <= 530:
            return found
    except (OSError, ValueError) as problem:
        print("القائمة المحفوظة بدل المحدّثة:", type(problem).__name__)
    return parse_list((HERE / "symbols.csv").read_text(encoding="utf-8"))


def wait_for_slot(schedule: str) -> None:
    """إذا وصل التشغيل المجدول بدري ننتظر الموعد. التشغيل اليدوي ما ينتظر."""
    found = re.match(r"(\d+) (\d+) ", schedule or "")
    now = datetime.now(NEW_YORK)
    until = now
    if found:
        start = now.replace(hour=int(found[2]), minute=int(found[1]), second=0, microsecond=0)
        until = start + timedelta(minutes=LEAD)
    if now.weekday() < 5 and clock(9, 30) <= max(now, until).time() < clock(9, 50):
        until = now.replace(hour=9, minute=50, second=0, microsecond=0)   # أول الجلسة الحجم مضلل
    seconds = (until - now).total_seconds()
    if 0 < seconds <= LEAD * 60 + 60:
        print(f"ننتظر {seconds / 60:.0f} دقيقة", flush=True)
        time.sleep(seconds)


def intraday(symbols: list[str], first: date, last: date, step: str, extended: bool = False) -> dict[str, pd.DataFrame]:
    """شموع داخل اليوم بتوقيت نيويورك."""
    import yfinance as yf

    found = {}
    for i in range(0, len(symbols), 100):
        part = symbols[i:i + 100]
        raw = yf.download(part, start=first.isoformat(), end=(last + timedelta(days=1)).isoformat(), interval=step,
                          group_by="ticker", auto_adjust=False, prepost=extended, progress=False, threads=8,
                          multi_level_index=True)
        if raw is None or raw.empty:
            continue
        raw.index = (raw.index.tz_localize("UTC") if raw.index.tz is None else raw.index).tz_convert(NEW_YORK)
        have = set(raw.columns.get_level_values(0))
        found |= {s: raw[s][["Close", "Volume"]].dropna() for s in part if s in have}
    return {s: f for s, f in found.items() if len(f)}


def phase(now: datetime) -> str:
    """pre / live / post. العطل والإغلاق المبكر تنعرف من تداول SPY نفسه."""
    if now.weekday() >= 5 or not clock(4) <= now.time() < clock(16, 15):
        return "post"
    if now.time() < clock(9, 30):
        return "pre"
    spy = intraday(["SPY"], now.date(), now.date(), "5m").get("SPY")
    if spy is None or now - spy.index[-1] > timedelta(minutes=40):
        return "post"
    return "live"


CURVE = [(570, 0.0), (600, .15), (630, .22), (660, .28), (720, .38), (780, .46), (840, .55), (900, .66), (930, .75), (960, 1.0)]


def share_by_curve(minute: float) -> float:
    for (m0, s0), (m1, s1) in zip(CURVE, CURVE[1:]):
        if minute <= m1:
            return s0 + (s1 - s0) * max(minute - m0, 0) / (m1 - m0)
    return 1.0


def volume_so_far(now: datetime, bars: pd.DataFrame) -> pd.Series:
    """حجم كل يوم لين هذا الوقت. الشمعة الجارية في الأيام السابقة تنحسب بقدر اللي مضى منها."""
    begin = bars.index.hour * 60 + bars.index.minute
    part = ((now.hour * 60 + now.minute - begin) / 15).to_numpy().clip(0, 1)
    part[(bars.index.date == now.date()) & (part > 0)] = 1
    return (bars["Volume"] * part).groupby(bars.index.date).sum()


def full_day_volume(now: datetime, bars: dict[str, pd.DataFrame], frames: dict[str, pd.DataFrame]) -> dict[str, float]:
    """يقدّر حجم جلسة اليوم كاملة لكل سهم: حجمه الحالي ÷ النسبة اللي يكمّلها عادةً لهذا الوقت."""
    today, history = now.date(), {}
    for symbol, b in bars.items():
        if symbol in frames:
            last_bar = b.groupby(b.index.date).apply(lambda x: x.index[-1].time())
            normal = [d for d, t in last_bar.items() if t >= clock(15, 30) and d != today]   # بدون أيام الإغلاق المبكر
            total = frames[symbol]["Volume"]
            total = pd.Series(total.to_numpy(dtype=float), index=total.index.date).reindex(normal)
            ratio = volume_so_far(now, b).reindex(normal) / total
            history[symbol] = ratio[(ratio > 0) & (ratio <= 1)]
    everything = pd.concat(history.values()) if history else pd.Series(dtype=float)
    usual = float(everything.median()) if len(everything) >= 50 else share_by_curve(now.hour * 60 + now.minute)
    result = {}
    for symbol, ratio in history.items():
        so_far = volume_so_far(now, bars[symbol]).get(today, 0)
        if so_far > 0:
            result[symbol] = so_far / max(float(ratio.median()) if len(ratio) >= 8 else usual, 0.02)
    return result


def clean(df: pd.DataFrame, now: datetime | None = None) -> pd.DataFrame:
    """يشيل الأيام الناقصة، وشمعة اليوم إذا السوق ما فتح للحين."""
    df = df[COLUMNS].dropna()
    df = df[(df[COLUMNS[:4]] > 0).all(axis=1)].sort_index()
    now = now or datetime.now(NEW_YORK)
    if len(df) and df.index[-1].date() == now.date() and now.time() < clock(9, 30):
        df = df.iloc[:-1]
    return df


def download(symbols: list[str], size: int = 100) -> dict[str, pd.DataFrame]:
    import yfinance as yf

    frames = {}
    for attempt in range(4):
        waiting = [s for s in symbols if s not in frames]
        if not waiting:
            break
        time.sleep(20 * attempt)
        for i in range(0, len(waiting), size):
            part = waiting[i:i + size]
            raw = yf.download(part, period="4y", interval="1d", group_by="ticker", auto_adjust=True,
                              progress=False, threads=8, multi_level_index=True)
            if raw is None or raw.empty:
                continue
            have = set(raw.columns.get_level_values(0))
            for symbol in part:
                if symbol in have:
                    df = clean(raw[symbol])
                    if len(df):
                        frames[symbol] = df
        print(f"محاولة {attempt + 1}: {len(frames)} من {len(symbols)}", flush=True)
    return frames


def num(value, digits=2):
    if value is None:
        return None
    value = float(value)
    return round(value, digits) if math.isfinite(value) else None


def with_volume(prices: pd.DataFrame, volume: float) -> pd.DataFrame:
    prices = prices.astype({"Volume": float})
    prices.iloc[-1, prices.columns.get_loc("Volume")] = volume
    return prices


def analyze(prices: pd.DataFrame, unfinished: bool = False) -> tuple[dict, dict]:
    if len(prices) <= MIN_BARS:
        raise ValueError(f"بياناته {len(prices)} يوم فقط")
    d = add_indicators(prices)
    last, before = d.iloc[-1], d.iloc[-2]
    price, atr, score = last["Close"], last["atr"], int(last["score"])
    test = backtest.run(d.iloc[:-1] if unfinished else d)   # الاختبار على أيام مكتملة فقط
    for part in ("score", "ema", "hold"):
        test[part] = {k: num(v, 3) if isinstance(v, float) else v for k, v in test[part].items()}
    summary = {
        "date": d.index[-1].strftime("%Y-%m-%d"), "price": num(price), "change": num(price / before["Close"] - 1, 4),
        "score": score, "decision": decide(score), "checks": {k: bool(last[k]) for k, _, _ in RULES},
        "stop": num(price - STOP_ATR * atr), "target": num(price + TARGET_ATR * atr),
        **{k: num(last[k]) for k in ("ema50", "sma200", "rsi", "macd", "macd_signal", "rvol", "bb_mid", "bb_upper")},
        "backtest": test,
    }
    tail = d.iloc[-CHART_BARS:]
    chart = {"date": [t.strftime("%Y-%m-%d") for t in tail.index]}
    for key, column in {"o": "Open", "h": "High", "l": "Low", "c": "Close", "ema50": "ema50",
                        "sma200": "sma200", "up": "bb_upper", "low": "bb_lower"}.items():
        chart[key] = [num(v) for v in tail[column]]
    return summary, chart


def previous(path: str | None) -> dict[str, dict]:
    try:
        return {s["symbol"]: s for s in json.loads(Path(path).read_text(encoding="utf-8"))["stocks"]}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def was(symbol: str, date: str, old: dict[str, dict]) -> str | None:
    """قرار اليوم السابق. إعادة التشغيل في نفس اليوم ما تضيّعه."""
    s = old.get(symbol)
    return None if not s else s.get("was") if s["date"] == date else s["decision"]


def write(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")), encoding="utf-8")


def excel(stocks: list[dict]) -> None:
    label = {"buy": "إشارة شراء", "watch": "ترقّب", "avoid": "تجنّب"}
    table = pd.DataFrame([{
        "الرمز": s["symbol"], "الشركة": s["name"], "القطاع": s["sector"], "التاريخ": s["date"], "الدرجة": s["score"],
        "القرار": label[s["decision"]], "السعر": s["price"], "التغير": s["change"], "وقف الخسارة": s["stop"],
        "الهدف": s["target"], "RSI": s["rsi"], "RVOL": s["rvol"]} for s in stocks])
    with pd.ExcelWriter(OUT / "results.xlsx", engine="openpyxl") as book:
        table.to_excel(book, index=False, sheet_name="النتائج")
        sheet = book.sheets["النتائج"]
        sheet.sheet_view.rightToLeft, sheet.freeze_panes, sheet.auto_filter.ref = True, "B2", sheet.dimensions
        for letter, width in zip("ABCDEFGHIJKL", (10, 30, 24, 13, 9, 13, 11, 10, 13, 11, 9, 9)):
            sheet.column_dimensions[letter].width = width
        for cell in sheet["H"][1:]:
            cell.number_format = "0.0%"


def premarket(symbols: list[str], today: date) -> dict[str, float]:
    bars = intraday(symbols, today, today, "5m", extended=True)
    early = {s: b[b.index.time < clock(9, 30)] for s, b in bars.items()}
    return {s: float(b["Close"].iloc[-1]) for s, b in early.items() if len(b)}


def main() -> None:
    wait_for_slot(os.getenv("SCHEDULE", ""))
    now = datetime.now(NEW_YORK)
    mode, today = phase(now), now.date()
    old = previous(sys.argv[1] if len(sys.argv) > 1 else None)
    names = universe()
    frames = download(list(names))
    volumes, early = {}, {}
    if mode == "live":
        bars = intraday(list(names), today - timedelta(days=30), today, "15m")
        now = datetime.now(NEW_YORK)
        volumes = full_day_volume(now, bars, frames)
    elif mode == "pre":
        early = premarket(list(names), today)
        if len(early) < 20:      # عطلة رسمية
            mode, early = "post", {}
    print("الوضع:", mode, "أحجام مقدّرة:", len(volumes), "أسعار ما قبل الافتتاح:", len(early))
    newest = max((f.index[-1] for f in frames.values()), default=None)
    (OUT / "data").mkdir(parents=True, exist_ok=True)
    stocks, errors = [], []
    for symbol, (name, sector) in names.items():
        try:
            if symbol not in frames:
                raise ValueError("ما وصلت بياناته")
            prices = frames[symbol]
            if (newest - prices.index[-1]).days > 7:
                raise ValueError("بياناته متوقفة")
            unfinished = mode == "live" and prices.index[-1].date() == today
            if unfinished:
                guess = volumes.get(symbol) or prices["Volume"].iloc[-1] / share_by_curve(now.hour * 60 + now.minute)
                prices = with_volume(prices, guess)
            summary, chart = analyze(prices, unfinished)
        except ValueError as problem:
            errors.append({"symbol": symbol, "error": str(problem)})
            continue
        if symbol in early:
            summary["pre"] = {"price": num(early[symbol]), "change": num(early[symbol] / summary["price"] - 1, 4)}
        stocks.append({"symbol": symbol, "name": name, "sector": sector, **summary,
                       "was": was(symbol, summary["date"], old)})
        write(OUT / "data" / f"{symbol}.json", chart)
    if len(stocks) < ENOUGH * len(names):
        sys.exit(f"وصل {len(stocks)} سهم من {len(names)}، فالنتائج السابقة باقية")
    stocks.sort(key=lambda s: (-s["score"], -(s["rvol"] or 0)))
    excel(stocks)
    write(OUT / "results.json", {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                 "mode": mode, "stocks": stocks, "errors": errors})
    count = {k: sum(s["decision"] == k for s in stocks) for k in ("buy", "watch", "avoid")}
    print("تم:", len(stocks), count, "ناقص:", [e["symbol"] for e in errors])


if __name__ == "__main__":
    main()
