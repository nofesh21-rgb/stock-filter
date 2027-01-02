"""اختبار تاريخي لاستراتيجيتين على آخر سنتين، مع مقارنة بالشراء والاحتفاظ.

1) score: استراتيجية الدرجة نفسها.
   الدخول بافتتاح اليوم التالي إذا وصلت الدرجة 75، والخروج عند وقف الخسارة أو الهدف،
   أو بافتتاح اليوم التالي إذا نزلت الدرجة تحت 50.
2) ema: احتفاظ طول ما EMA20 فوق EMA50 (إشارة اليوم السابق).

إذا لمس السعر الوقف والهدف في نفس اليوم نحسبها خسارة، لأن البيانات اليومية ما توضح أيهم أول.
"""
import pandas as pd

from strategy import BUY_AT, STOP_ATR, TARGET_ATR, WATCH_AT

WINDOW = 504    # تقريباً سنتين تداول
COST = 0.0005   # 0.05% تكلفة كل عملية شراء أو بيع


def max_drawdown(equity: pd.Series) -> float:
    return float((equity / equity.cummax() - 1).min())


def _window(d: pd.DataFrame) -> pd.DataFrame:
    return d[d["sma200"].notna()].iloc[-WINDOW:]


def score_backtest(d: pd.DataFrame, cost: float = COST) -> dict:
    d = _window(d)
    bars = list(d[["Open", "High", "Low", "Close", "atr", "score"]].itertuples(index=False, name=None))
    cash, shares, paid, stop, target = 1.0, 0.0, 0.0, 0.0, 0.0
    trades, curve = [], [1.0]

    def sell(price):
        nonlocal cash, shares
        cash = shares * price * (1 - cost)
        trades.append(cash / paid - 1)
        shares = 0.0

    for (_, _, _, _, atr, score), (open_, high, low, close, _, _) in zip(bars, bars[1:]):
        if shares and score < WATCH_AT:
            sell(open_)
        elif not shares and score >= BUY_AT and atr > 0:
            paid = cash
            shares = cash * (1 - cost) / open_
            stop, target = open_ - STOP_ATR * atr, open_ + TARGET_ATR * atr
        if shares:
            if low <= stop:
                sell(min(open_, stop))     # فجوة تحت الوقف = تنفيذ بسعر الافتتاح
            elif high >= target:
                sell(max(open_, target))
        curve.append(shares * close if shares else cash)

    equity = pd.Series(curve)
    wins = sum(t > 0 for t in trades)
    return {
        "return": equity.iloc[-1] - 1,
        "win_rate": wins / len(trades) if trades else None,
        "max_drawdown": max_drawdown(equity),
        "trades": len(trades),
        "open": bool(shares),
    }


def ema_backtest(d: pd.DataFrame, cost: float = COST) -> dict:
    held = (d["ema20"] > d["ema50"]).astype(int).shift(1, fill_value=0)
    d = _window(d)
    held = held.loc[d.index].copy()
    held.iloc[0] = 0
    daily = held * d["Close"].pct_change().fillna(0)
    equity = (1 + daily - cost * held.diff().abs().fillna(0)).cumprod()
    days = int(held.sum())
    return {
        "return": equity.iloc[-1] - 1,
        "win_rate": float((daily > 0).sum() / days) if days else None,   # نسبة الأيام الرابحة
        "max_drawdown": max_drawdown(equity),
        "trades": int((held.diff() == 1).sum()),
        "open": bool(held.iloc[-1]),
    }


def run(d: pd.DataFrame) -> dict:
    w = _window(d)
    hold = w["Close"] / w["Close"].iloc[0]
    return {
        "from": w.index[0].strftime("%Y-%m-%d"),
        "to": w.index[-1].strftime("%Y-%m-%d"),
        "score": score_backtest(d),
        "ema": ema_backtest(d),
        "hold": {"return": hold.iloc[-1] - 1, "max_drawdown": max_drawdown(hold)},
    }
