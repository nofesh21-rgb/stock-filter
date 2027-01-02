"""استراتيجية الدرجة من 100: الاتجاه 30، الزخم 30، السيولة 20، المخاطرة 20.

كل الأرقام اللي ممكن تبغى تعدلها موجودة في أول الملف.
"""
import pandas as pd

RSI_LOW, RSI_HIGH = 45, 68   # نطاق RSI المقبول
RVOL_MIN = 1.2               # حجم التداول مقارنة بمتوسط 20 يوم
BUY_AT, WATCH_AT = 75, 50    # حدود القرار
STOP_ATR, TARGET_ATR = 2, 3  # وقف الخسارة والهدف بمضاعفات ATR
MIN_BARS = 200               # أقل عدد أيام لازم عشان نحسب SMA200

# (المفتاح، الفئة، النقاط)
RULES = [
    ("above_ema50", "trend", 15),
    ("ema50_above_sma200", "trend", 15),
    ("rsi_ok", "momentum", 15),
    ("macd_ok", "momentum", 15),
    ("rvol_ok", "liquidity", 20),
    ("bollinger_ok", "risk", 20),
]


def add_indicators(prices: pd.DataFrame) -> pd.DataFrame:
    """يضيف المؤشرات والشروط والدرجة لكل يوم. لا يستخدم أي بيانات من المستقبل."""
    d = prices.copy()
    close, high, low, volume = d["Close"], d["High"], d["Low"], d["Volume"]

    d["ema20"] = close.ewm(span=20, adjust=False).mean()
    d["ema50"] = close.ewm(span=50, adjust=False).mean()
    d["sma200"] = close.rolling(200).mean()

    change = close.diff()
    gain = change.clip(lower=0).rolling(14).mean().clip(lower=0)
    loss = (-change).clip(lower=0).rolling(14).mean().clip(lower=0)
    d["rsi"] = (100 * gain / (gain + loss)).where(gain + loss > 0, 50.0).where(gain.notna())

    d["macd"] = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    d["macd_signal"] = d["macd"].ewm(span=9, adjust=False).mean()

    d["rvol"] = volume / volume.rolling(20).mean()

    d["bb_mid"] = close.rolling(20).mean()
    spread = 2 * close.rolling(20).std()
    d["bb_upper"], d["bb_lower"] = d["bb_mid"] + spread, d["bb_mid"] - spread

    previous = close.shift(1)
    true_range = pd.concat([high - low, (high - previous).abs(), (low - previous).abs()], axis=1).max(axis=1)
    d["atr"] = true_range.rolling(14).mean()

    d["above_ema50"] = close > d["ema50"]
    d["ema50_above_sma200"] = d["ema50"] > d["sma200"]
    d["rsi_ok"] = d["rsi"].between(RSI_LOW, RSI_HIGH)
    d["macd_ok"] = d["macd"] > d["macd_signal"]
    d["rvol_ok"] = d["rvol"] >= RVOL_MIN
    d["bollinger_ok"] = (close >= d["bb_mid"]) & (close < d["bb_upper"])

    d["score"] = sum(d[key].astype(int) * points for key, _, points in RULES)
    return d


def decide(score: int) -> str:
    """buy = إشارة شراء، watch = ترقّب، avoid = تجنّب."""
    if score >= BUY_AT:
        return "buy"
    return "watch" if score >= WATCH_AT else "avoid"
