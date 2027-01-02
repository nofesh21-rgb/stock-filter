"""يفرز أسهم S&P 500 بدرجة من 100 ويكتب النتائج في score/out. يشغّله .github/workflows/score.yml

python score/update.py [results.json السابق]
"""
import csv
import io
import json
import math
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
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


def clean(df: pd.DataFrame, now: datetime | None = None) -> pd.DataFrame:
    """يشيل الأيام الناقصة وشمعة اليوم إذا السوق ما قفل."""
    df = df[COLUMNS].dropna()
    df = df[(df[COLUMNS[:4]] > 0).all(axis=1)].sort_index()
    now = now or datetime.now(NEW_YORK)
    if len(df) and df.index[-1].date() == now.date() and (now.hour, now.minute) < (16, 15):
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


def analyze(prices: pd.DataFrame) -> tuple[dict, dict]:
    if len(prices) <= MIN_BARS:
        raise ValueError(f"بياناته {len(prices)} يوم فقط")
    d = add_indicators(prices)
    last, before = d.iloc[-1], d.iloc[-2]
    price, atr, score = last["Close"], last["atr"], int(last["score"])
    test = backtest.run(d)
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


def main() -> None:
    old = previous(sys.argv[1] if len(sys.argv) > 1 else None)
    names = universe()
    frames = download(list(names))
    newest = max((f.index[-1] for f in frames.values()), default=None)
    (OUT / "data").mkdir(parents=True, exist_ok=True)
    stocks, errors = [], []
    for symbol, (name, sector) in names.items():
        try:
            if symbol not in frames:
                raise ValueError("ما وصلت بياناته")
            if (newest - frames[symbol].index[-1]).days > 7:
                raise ValueError("بياناته متوقفة")
            summary, chart = analyze(frames[symbol])
        except ValueError as problem:
            errors.append({"symbol": symbol, "error": str(problem)})
            continue
        stocks.append({"symbol": symbol, "name": name, "sector": sector, **summary,
                       "was": was(symbol, summary["date"], old)})
        write(OUT / "data" / f"{symbol}.json", chart)
    if len(stocks) < ENOUGH * len(names):
        sys.exit(f"وصل {len(stocks)} سهم من {len(names)}، فالنتائج السابقة باقية")
    stocks.sort(key=lambda s: (-s["score"], -(s["rvol"] or 0)))
    excel(stocks)
    write(OUT / "results.json", {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                 "stocks": stocks, "errors": errors})
    count = {k: sum(s["decision"] == k for s in stocks) for k in ("buy", "watch", "avoid")}
    print("تم:", len(stocks), count, "ناقص:", [e["symbol"] for e in errors])


if __name__ == "__main__":
    main()
