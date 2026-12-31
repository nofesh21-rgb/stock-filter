#!/usr/bin/env python3
"""فلتر الارتكاز والبري والسوق: يسحب البيانات قبل الافتتاح ووقت السوق وبعد الإغلاق ويكتب site/data.json

المصادر: Alpaca (الأسعار والحجم)، SEC (الطرح وعدد الأسهم)، Interactive Brokers (الشورت المتاح).
الأسرار المطلوبة: ALPACA_KEY و ALPACA_SECRET و SEC_EMAIL (إيميلك، SEC تشترطه). اختيارية: SITE_PASS و NTFY_TOPIC.
"""
import base64, ftplib, gzip, json, os, re, shutil, sys, time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

# ---------- الإعدادات: غيّرها براحتك ----------
MOVE_MIN = 10            # أقل ارتفاع بالبري %
MOVE_USD = 300_000       # أقل سيولة بالبري $
PRICE = (0.5, 20)        # نطاق سعر أسهم المضاربة
LIVE_PRICE = (0.5, 10)   # نطاق السعر وقت السوق
LIVE_USD = 1_000_000     # أقل سيولة وقت السوق $
LIVE_RV = 2              # السيولة كم ضعف المعتاد لنفس الوقت
LIVE_RSI = 40            # أعلى RSI يومي لقائمة الدعم
PEAK_DAYS = 20           # القمة السابقة: أعلى سعر في آخر كم جلسة
NEAR_SUP = 1.05          # أبعد مسافة فوق الدعم (5%)
OFFER_DAYS = 90          # الطرح خلال كم يوم يستبعد السهم
MCAP = (2, 50)           # الماركت كاب بالمليون
SHORT_MAX = 20_000
BACKFILL = 10            # جلسات سابقة تنحسب نتائجها أول تشغيل
OFFER_FORMS = re.compile(r"^(424B\d?|S-1|S-1MEF|S-3|S-3ASR|S-3MEF|F-1|F-1MEF|F-3|F-3ASR|F-3MEF)(/A)?$")

ET = ZoneInfo("America/New_York")
DATA = "https://data.alpaca.markets"
TRADE = ["https://paper-api.alpaca.markets", "https://api.alpaca.markets"]
REPO = os.environ.get("GITHUB_REPOSITORY", "")
SEC_EMAIL = os.environ.get("SEC_EMAIL", "").strip()
SEC_UA = {"User-Agent": f"Stock Filter {SEC_EMAIL}", "Accept-Encoding": "gzip, deflate"}
OFFER_NEWS = re.compile(r"public offering|registered direct|private placement|at-the-market|securities offering|offering of|(prices|pricing|proposed|upsized|closing of|closes)\b.*\boffering|warrant inducement|equity line", re.I)
NOTES = []


def now():
    return datetime.now(ET)


def key():
    k = {"APCA-API-KEY-ID": os.environ.get("ALPACA_KEY", "").strip(),
         "APCA-API-SECRET-KEY": os.environ.get("ALPACA_SECRET", "").strip()}
    if not all(k.values()):
        sys.exit("خطأ: ناقص ALPACA_KEY أو ALPACA_SECRET في Settings > Secrets and variables > Actions")
    return k


# ---------- الشبكة ----------
_last = {}


def get(url, params=None, headers=None, gap=0.0, ok404=False, raw=False):
    host = url.split("/")[2]
    for i in range(6):
        wait = _last.get(host, 0) + gap - time.time()
        if wait > 0:
            time.sleep(wait)
        _last[host] = time.time()
        try:
            r = requests.get(url, params=params, headers=headers, timeout=60)
        except requests.RequestException:
            time.sleep(2 * (i + 1))
            continue
        if r.status_code == 200:
            return r.content if raw else r.json()
        if r.status_code == 404 and ok404:
            return None
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(5 * (i + 1))
            continue
        raise RuntimeError(f"{host} رد {r.status_code}: {r.text[:200]}")
    raise RuntimeError(f"{host} ما رد بعد 6 محاولات")


def trade(path, params=None):
    err = None
    for h in TRADE:                       # مفاتيح الحساب التجريبي أو الحقيقي
        try:
            return get(h + path, params, key(), 0.32)
        except RuntimeError as e:
            err = e
            if " 401" not in str(e) and " 403" not in str(e):
                raise
    sys.exit(f"خطأ: مفتاح Alpaca مرفوض، تأكد من النسخ. {err}")


def iso(t):
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def bars(symbols, tf, start, end, size=300):
    """{رمز: [(وقت, افتتاح, أعلى, أدنى, إغلاق, حجم, متوسط موزون)]}"""
    out, symbols = {}, sorted(set(symbols))
    for i in range(0, len(symbols), size):
        p = {"symbols": ",".join(symbols[i:i + size]), "timeframe": tf, "start": start, "end": end,
             "limit": 10000, "adjustment": "split", "feed": "sip", "sort": "asc"}
        while True:
            j = get(DATA + "/v2/stocks/bars", p, key(), 0.32)
            for s, b in (j.get("bars") or {}).items():
                out.setdefault(s, []).extend((x["t"], x["o"], x["h"], x["l"], x["c"], x["v"], x.get("vw") or x["c"]) for x in b)
            if not j.get("next_page_token"):
                break
            p["page_token"] = j["next_page_token"]
    return out


def daily(symbols, start, end):
    """شموع يومية: (تاريخ, افتتاح, أعلى, أدنى, إغلاق, حجم)"""
    cap = now() - timedelta(minutes=16)
    stop = min(datetime(end.year, end.month, end.day, 23, 59, tzinfo=ET), cap)
    raw = bars(symbols, "1Day", start.isoformat(), iso(stop))
    return {s: [(datetime.fromisoformat(x[0].replace("Z", "+00:00")).astimezone(ET).date(), *x[1:6]) for x in b] for s, b in raw.items()}


BAD = re.compile(r"\b(ETF|ETN|ETNs|Fund|Warrants?|Rights?|Units?|Preferred|Preference|Notes?|Debentures?|Acquisition|2X|3X|UltraPro|ProShares|Direxion|iShares|GraniteShares|SPDR|QQQ|Trust, Series)\b|%", re.I)


def universe():
    out = {}
    for a in trade("/v2/assets", {"status": "active", "asset_class": "us_equity"}):
        s, n = a["symbol"], a.get("name") or ""
        if a.get("exchange") in ("NASDAQ", "NYSE", "AMEX") and re.fullmatch(r"[A-Z]{1,5}", s) \
                and not (len(s) == 5 and s[-1] in "WRU") and not BAD.search(n):
            out[s] = re.sub(r"\s*(,?\s*(Inc|Corp|Ltd|Limited|Corporation|Holdings?)\.?)?\s*(Class [A-C])?\s*(Common (Stock|Shares)|Ordinary Shares?|American Depositary Shares?).*$", "", n)[:40] + ("|ADR" if re.search("Depositary|ADR|ADS", n) else "")
    return out


def calendar(d):
    c = trade("/v2/calendar", {"start": (d - timedelta(days=40)).isoformat(), "end": (d + timedelta(days=7)).isoformat()})
    return {date.fromisoformat(x["date"]): (x["open"], x["close"]) for x in c}


def at(d, hm):
    h, m = map(int, hm.split(":"))
    return datetime(d.year, d.month, d.day, h, m, tzinfo=ET)


# ---------- الشورت المتاح ----------
def shorts():
    try:
        buf = []
        with ftplib.FTP("ftp2.interactivebrokers.com", "shortstock", "", timeout=60) as f:
            f.retrlines("RETR usa.txt", buf.append)
        return parse_shorts(buf)
    except Exception as e:
        NOTES.append("ملف الشورت ما انسحب اليوم")
        print("shorts:", e)
        return None


def parse_shorts(lines):
    head, out = None, {}
    for ln in lines:
        c = ln.strip().split("|")
        if c[0].upper() == "#SYM":
            head = [x.strip("# ").upper() for x in c]
        elif head and not ln.startswith("#") and len(c) >= len(head) - 1:
            r = dict(zip(head, c))
            n = re.sub(r"[^\d]", "", r.get("AVAILABLE", ""))
            if n:
                out[r["SYM"].strip()] = int(n)
    return out or None


# ---------- SEC: الطرح وعدد الأسهم ----------
class Sec:
    def __init__(self, cache):
        self.cache, self.sub, self.map, self.ok, self.told = cache, {}, None, True, {}

    def cik(self, s):
        if self.map is None:
            try:
                if "@" not in SEC_EMAIL:
                    raise RuntimeError("SEC_EMAIL ناقص في أسرار المستودع")
                j = get("https://www.sec.gov/files/company_tickers.json", None, SEC_UA, 0.13)
                self.map = {x["ticker"]: int(x["cik_str"]) for x in j.values()}
            except RuntimeError as e:
                print("sec:", e)
                self.map, self.ok = {}, False
        return self.map.get(s)

    def bulk(self, day):
        """فهرس كل ملفات الطرح وعدد أسهم كل الشركات بطلبات قليلة"""
        self.idx, self.sh = None, {}
        if self.cik("AAPL") is None and not self.map:
            return
        try:
            idx, d = {}, day - timedelta(days=OFFER_DAYS)
            for y, q in sorted({(x.year, (x.month + 2) // 3) for x in (d, d + timedelta(days=45), day)}):
                txt = get(f"https://www.sec.gov/Archives/edgar/full-index/{y}/QTR{q}/master.gz", None, SEC_UA, 0.2, True, True)
                for ln in gzip.decompress(txt).decode("latin-1").splitlines() if txt else []:
                    c = ln.split("|")
                    if len(c) == 5 and OFFER_FORMS.match(c[2]):
                        idx.setdefault(int(c[0]), []).append((c[3], c[2], "https://www.sec.gov/Archives/" + c[4]))
            self.idx = {k: sorted(v, reverse=True) for k, v in idx.items()}
        except (RuntimeError, OSError) as e:
            print("sec index:", e)
            self.ok = False
        y, q = day.year, (day.month + 2) // 3
        for _ in range(5):
            try:
                j = get(f"https://data.sec.gov/api/xbrl/frames/dei/EntityCommonStockSharesOutstanding/shares/CY{y}Q{q}I.json", None, SEC_UA, 0.2, True)
                for x in (j or {}).get("data", []):
                    if x["val"] and x["end"] > self.sh.get(x["cik"], ("",))[0]:
                        self.sh[x["cik"]] = (x["end"], x["val"])
            except RuntimeError as e:
                print("sec frames:", e)
                break
            y, q = (y, q - 1) if q > 1 else (y - 1, 4)
        print("sec index", len(self.idx or {}), "shares", len(self.sh))

    def quick(self, s, day, sp):
        """(طرح, عدد الأسهم) من الفهرس"""
        c = self.cik(s)
        if c is None or self.idx is None:
            return None, None
        lo = (day - timedelta(days=OFFER_DAYS)).isoformat()
        o = next(({"f": f, "d": d, "u": u} for d, f, u in self.idx.get(c, []) if lo <= d <= day.isoformat()), False)
        end, n = self.sh.get(c, ("", None))
        for d, ratio in sp or []:
            if n and d > end:
                n *= ratio
        return o, n

    def filings(self, s):
        c = self.cik(s)
        if c is None:
            return None
        if c not in self.sub:
            try:
                r = (get(f"https://data.sec.gov/submissions/CIK{c:010d}.json", None, SEC_UA, 0.13, True) or {}).get("filings", {}).get("recent", {})
                self.sub[c] = [(f, d, f"https://www.sec.gov/Archives/edgar/data/{c}/{a.replace('-', '')}/{p}") for f, d, a, p in
                               zip(r.get("form", []), r.get("filingDate", []), r.get("accessionNumber", []), r.get("primaryDocument", [])) if OFFER_FORMS.match(f)]
            except RuntimeError as e:
                print("sec:", e)
                self.sub[c] = None
        return self.sub[c]

    def offer(self, s, day):
        """None = ما انفحص، False = نظيف، dict = عليه طرح"""
        f = self.filings(s)
        lo, hi = (day - timedelta(days=OFFER_DAYS)).isoformat(), day.isoformat()
        for d, u in self.told.get(s, []):   # خبر طرح من Alpaca
            if lo <= d <= hi:
                return {"f": "حسب خبر", "d": d, "u": u}
        if f is None:
            return None
        for form, d, u in f:
            if lo <= d <= hi:
                return {"f": form, "d": d, "u": u}
        return False

    def tell(self, symbols, day):
        """يدور أخبار الطرح في آخر 90 يوم، احتياط لو SEC رفضت أو تأخرت"""
        symbols = sorted(set(symbols))
        for i in range(0, len(symbols), 30):
            p = {"symbols": ",".join(symbols[i:i + 30]), "limit": 50, "sort": "desc", "start": (day - timedelta(days=OFFER_DAYS)).isoformat()}
            for _ in range(20):
                try:
                    j = get(DATA + "/v1beta1/news", p, key(), 0.32)
                except RuntimeError as e:
                    print("news:", e)
                    return
                for n in j.get("news") or []:
                    if len(n.get("symbols") or []) <= 3 and OFFER_NEWS.search(n.get("headline") or ""):
                        for s in n["symbols"]:
                            self.told.setdefault(s, []).append((n["created_at"][:10], n.get("url") or ""))
                if not j.get("next_page_token"):
                    break
                p["page_token"] = j["next_page_token"]

    def shares(self, s, splits):
        c = self.cik(s)
        if c is None:
            return None
        k, today = str(c), now().date()
        r = self.cache.get(k)
        if not r or (today - date.fromisoformat(r["at"])).days > 6:
            r = {"at": today.isoformat(), "n": None, "d": None}
            try:
                j = get(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{c:010d}/dei/EntityCommonStockSharesOutstanding.json", None, SEC_UA, 0.13, True)
                f = max((j or {}).get("units", {}).get("shares", []), key=lambda x: (x["end"], x.get("filed", "")), default=None)
                if f:
                    r.update(n=f["val"], d=f["end"])
            except RuntimeError as e:
                print("sec:", e)
            self.cache[k] = r
        if not r["n"] or (today - date.fromisoformat(r["d"])).days > 540:
            return None
        n = r["n"]
        for d, ratio in splits.get(s, []):
            if d > r["d"]:
                n *= ratio
        return n


def splits(day):
    out, p = {}, {"types": "reverse_split", "start": (day - timedelta(days=400)).isoformat(), "end": day.isoformat(), "limit": 1000}
    while True:
        j = get(DATA + "/v1/corporate-actions", p, key(), 0.32)
        for x in (j.get("corporate_actions") or {}).get("reverse_splits") or []:
            for s in {x.get("new_symbol") or x["symbol"], x["symbol"]}:
                out.setdefault(s, []).append((x["ex_date"], float(x["new_rate"]) / float(x["old_rate"])))
        if not j.get("next_page_token"):
            break
        p["page_token"] = j["next_page_token"]
    return {s: sorted(set(v)) for s, v in out.items()}


def news(symbols, day):
    out = {}
    for i in range(0, len(symbols), 40):
        try:
            j = get(DATA + "/v1beta1/news", {"symbols": ",".join(symbols[i:i + 40]), "limit": 50, "sort": "desc",
                                            "start": (day - timedelta(days=3)).isoformat()}, key(), 0.32)
        except RuntimeError as e:
            print("news:", e)
            return out
        for n in j.get("news") or []:
            if len(n.get("symbols") or []) <= 5:
                for s in n["symbols"]:
                    out.setdefault(s, {"t": n["headline"][:160], "u": n.get("url") or "", "d": n["created_at"]})
    return out


# ---------- الحسابات ----------
def r4(x):
    return None if x is None else round(x, 4)


def zones(b):
    """مناطق وقف عندها السعر من ذيول ورؤوس الشموع: [[السعر, كم مرة اختبره]]"""
    b = b[-250:]
    H, L, pts = [x[2] for x in b], [x[3] for x in b], []
    for i in range(len(b)):
        w = slice(max(0, i - 3), i + 4)
        if H[i] == max(H[w]):
            pts.append(H[i])
        if L[i] == min(L[w]):
            pts.append(L[i])
        if b[i][4] < b[i][1] * 0.92:        # شمعة هابطة كبيرة: رأسها وذيلها
            pts += [H[i], L[i]]
    pts.sort()
    G = []
    for p in pts:
        if G and p <= G[-1][0] * 1.03:
            G[-1].append(p)
        else:
            G.append([p])
    return [[r4(sum(g) / len(g)), len(g)] for g in G]


def levels(b, price):
    """أقرب 3 دعوم و3 مقاومات يومية للسعر"""
    lv = zones(b)
    return {"s": [x for x in reversed(lv) if x[0] < price * 0.995][:3], "r": [x for x in lv if x[0] > price * 1.005][:3]}


def strongest(lv, price):
    """أكثر دعم وأكثر مقاومة انختبرت ضمن 40% من السعر، ومرتين كحد أدنى"""
    f = lambda side: max((x for x in lv if x[1] >= 2 and side(x[0])), key=lambda x: (x[1], -abs(x[0] - price)), default=None)
    return {"s": f(lambda z: price * 0.6 <= z < price * 0.995), "r": f(lambda z: price * 1.005 < z <= price * 1.4)}


def rsi(c, n=14):
    if len(c) < n + 2:
        return []
    up = dn = 0.0
    out = []
    for i in range(1, len(c)):
        d = c[i] - c[i - 1]
        u, v = max(d, 0), max(-d, 0)
        if i <= n:
            up, dn = up + u / n, dn + v / n
        else:
            up, dn = (up * (n - 1) + u) / n, (dn * (n - 1) + v) / n
        if i >= n:
            out.append(100 - 100 / (1 + up / dn) if dn else 100.0)
    return out


def ertikaz(b, sp):
    """يقرأ الشموع اليومية ويطلع بيانات السهم للمراحل الأربع"""
    n = len(b)
    if n < 60:                                # سهم جديد: اللي يتوفر بس
        lv, avg = levels(b, b[-1][4]), sum(x[5] for x in b[-21:-1]) / max(1, len(b[-21:-1])) or 1
        e = {k: "" for k in ("sweep", "held", "low52", "rsi", "ma20", "ma30", "ma50", "rise", "split")}
        e.update(price=b[-1][4], sup=r4(min(x[3] for x in b[-30:])), usd=round(b[-1][5] * b[-1][4]), rv=round(b[-1][5] / avg, 1), avg=round(avg),
                 isp="yes" if sp else "no", grp="no", sr=lv, res=lv["r"][0][0] if lv["r"] else "", few=n)
        if sp:
            e["split"] = sp[-1][0]
        return e
    H, L, C, V = ([x[i] for x in b] for i in (2, 3, 4, 5))
    sup = low = None
    for k in range(min(20, n - 31), 0, -1):
        base = min(L[n - k - 30:n - k])
        if L[n - k] < base and 1 - min(L[n - k:]) / base <= 0.155:
            sup, low = base, min(L[n - k:])
            break
    if sup is None:
        sup = min(L[-30:])
    held = ""
    if low is not None:
        held, j = 0, n - 1 - L[::-1].index(low)
        for i in range(n - 1, j - 1, -1):
            if C[i] < sup:
                break
            held += 1
    s = {"price": C[-1], "sup": r4(sup), "sweep": r4(low) if low is not None else "", "held": held,
         "low52": r4(min(L[-252:])), "rsi": round(min(rsi(C)[-20:]), 1)}
    for m in (20, 30, 50):
        s[f"ma{m}"] = r4(sum(C[-m:]) / m)
    avg = sum(V[-21:-1]) / 20 or 1
    s.update(usd=round(V[-1] * C[-1]), rv=round(V[-1] / avg, 1), avg=round(avg))
    s.update(isp="no", split="", rise="")
    if sp:
        d = sp[-1][0]
        s.update(isp="yes", split=d)
        i = next((i for i, x in enumerate(b) if x[0].isoformat() >= d), None)
        if i:
            s["rise"] = "yes" if H[i] / C[i - 1] - 1 > 0.20 else "no"
    s["grp"] = "no"
    for i in range(max(1, n - 10), n):       # شمعة طلعت 20% وفوق ورجّعت أغلبها: أثر قروبات محتمل
        j = H[i] / C[i - 1] - 1
        if j >= 0.20 and (H[i] - C[i]) / (H[i] - C[i - 1]) >= 0.66:
            s.update(grp="", grpInfo=f"افحص القروبات: شمعة طلعت {j * 100:.0f}% ورجعت يوم {b[i][0].day}/{b[i][0].month}")
    lv = levels(b, C[-1])
    s["sr"] = lv
    s["res"] = lv["r"][0][0] if lv["r"] else ""
    return s


def stage(s, need_split=True, count=False):
    """نفس منطق الصفحة: 0 مستبعد، 1 إلى 4 المرحلة، 5 مكتمل"""
    v = lambda k: None if s.get(k) in ("", None) else float(s[k])
    p, sup, raw = v("price"), v("sup"), v("sweep")
    low = raw if raw is not None else (p if p is not None and sup and p < sup else None)
    if low is not None and p is not None:
        low = min(low, p)
    dep = int((1 - low / sup) * 100 * 10 + 0.5) / 10 if sup and low is not None else None
    if not count and (s.get("off") == "yes" or s.get("grp") == "yes" or (dep is not None and dep > 15)):
        return 0
    c = [(1, s.get("off") == "no"), (1, s.get("grp") == "no"),
         (1, v("mcap") is not None and MCAP[0] <= v("mcap") <= MCAP[1]), (1, v("short") is not None and v("short") < SHORT_MAX)]
    if need_split or s.get("isp") == "yes":
        d = (now().date() - date.fromisoformat(s["split"])).days if s.get("split") else -1
        c.append((1, s.get("isp") == "yes" and d >= 20 and s.get("rise") == "no"))
    gap = int((1 - v("low52") / sup) * 100 * 10 + 0.5) / 10 if sup and v("low52") is not None else None
    ma = [v(f"ma{m}") for m in (20, 30, 50) if v(f"ma{m}") is not None]
    c += [(2, v("rsi") is not None and v("rsi") < 35), (2, gap is not None and gap <= 15),
          (3, dep is not None and 5 <= dep <= 15), (3, p is not None and bool(sup) and p >= sup), (3, (v("held") or 0) >= 3),
          (4, p is not None and any(p >= m for m in ma))]
    if count:
        return sum(ok for _, ok in c)
    return min([k for k, ok in c if not ok], default=5)


def session_rows(day, pm, D, names):
    """يجمع شموع 5 دقايق لجلسة (بري أو أفتر) ويقارنها بآخر إغلاق قبلها"""
    out = []
    for s, b in pm.items():
        prev = [x for x in D.get(s, []) if x[0] < day]
        if not prev or not b or not prev[-1][4]:
            continue
        vol = sum(x[5] for x in b)
        usd = sum(x[5] * x[6] for x in b)
        avg = sum(x[5] for x in prev[-20:]) / len(prev[-20:]) or 1
        p, pc = b[-1][4], prev[-1][4]
        out.append({"s": s, "n": names.get(s, "").split("|")[0], "p": r4(p), "prev": r4(pc), "chg": round((p / pc - 1) * 100, 1), "vol": int(vol), "usd": round(usd),
                    "rv": round(vol / avg, 2), "hi": r4(max(x[2] for x in b)), "vw": r4(usd / vol) if vol else r4(p)})
    return out


def pick(rows):
    return sorted((r for r in rows if r["chg"] >= MOVE_MIN and r["usd"] >= MOVE_USD and PRICE[0] <= r["p"] <= PRICE[1]), key=lambda r: -r["usd"])


def checks(r, hist):
    lv = levels(hist, r["p"]) if hist else {"s": [], "r": []}
    room = (lv["r"][0][0] / r["p"] - 1) * 100 if lv["r"] else None
    r.update(sr=lv, room=None if room is None else round(room, 1),
             ck=[int(r["usd"] >= 1_000_000), int(r["rv"] >= 0.5), int(r["p"] >= r["vw"]), int(r["p"] >= r["hi"] * 0.9), int(room is None or room >= 10)])
    return r


def stats(hist):
    def f(h):
        if not h:
            return None
        g = [(x["h"] / x["o"] - 1) * 100 for x in h]
        return {"n": len(h), "hi10": round(100 * sum(x >= 10 for x in g) / len(h)), "up": round(100 * sum(x["c"] > x["o"] for x in h) / len(h)),
                "down10": round(100 * sum(x["c"] <= x["o"] * 0.9 for x in h) / len(h))}
    if not hist:
        return None
    return {"days": len({x["d"] for x in hist}), "all": f(hist), "strong": f([x for x in hist if x["k"] >= 4]), "weak": f([x for x in hist if x["k"] < 4])}


# ---------- الحفظ ----------
def _aes(pw, salt):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.hashes import SHA256
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    return AESGCM(PBKDF2HMAC(SHA256(), 32, salt, 200_000).derive(pw.encode()))


def dump(path, obj):
    t, pw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")), os.environ.get("SITE_PASS", "").strip()
    if pw:
        salt, iv = os.urandom(16), os.urandom(12)
        e = lambda b: base64.b64encode(b).decode()
        t = json.dumps({"enc": 1, "salt": e(salt), "iv": e(iv), "ct": e(_aes(pw, salt).encrypt(iv, t.encode(), None))})
    with open(path, "w", encoding="utf-8") as f:
        f.write(t)


def undo(j):
    if j and j.get("enc"):
        d = base64.b64decode
        j = json.loads(_aes(os.environ.get("SITE_PASS", "").strip(), d(j["salt"])).decrypt(d(j["iv"]), d(j["ct"]), None))
    return j


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return undo(json.load(f))
    except FileNotFoundError:
        return {}
    except Exception as e:
        print("state reset:", type(e).__name__)
        return {}


def ntfy(title, lines):
    t = os.environ.get("NTFY_TOPIC", "").strip()
    if t and lines:
        try:
            requests.post("https://ntfy.sh", json={"topic": t, "title": title, "message": "\n".join(lines)}, timeout=20)
        except requests.RequestException as e:
            print("ntfy:", type(e).__name__)


# ---------- التشغيل ----------
def window(day, a, b, names):
    end = min(b, now() - timedelta(minutes=16))
    return bars(names, "5Min", iso(a), iso(end - timedelta(seconds=1)), 400) if end > a else {}


def year(symbols, day):
    return daily(symbols, day - timedelta(days=370), day) if symbols else {}


def build(day, names, sec, sp, sh):
    """بيانات كل سهم في السوق، يقراها قسم «افحص سهم»"""
    out, S = {}, sorted(names)
    for i in range(0, len(S), 600):
        for s, b in year(S[i:i + 600], day).items():
            if len(b) < 6 or b[-1][0] < day - timedelta(days=10):
                continue
            e = ertikaz(b, sp.get(s))
            o, n = sec.quick(s, day, sp.get(s))
            if names[s].endswith("|ADR"):
                n = None
            e.update(sym=s, n=names[s].split("|")[0], close=b[-1][4], chg=round((b[-1][4] / b[-2][4] - 1) * 100, 1), shares=round(n / 1e6, 3) if n else "",
                     off="" if o is None else "yes" if o else "no", offInfo=o or None)
            out[s] = e
    return out


def refresh(recs, sh, pm=None):
    for s, e in recs.items():
        e["short"] = "" if sh is None else sh.get(s, 0)
        e.pop("pm", None)
        e["price"] = e["close"]
        b = (pm or {}).get(s)
        if b:
            usd = sum(x[5] * x[6] for x in b)
            e["pm"] = {"p": b[-1][4], "chg": round((b[-1][4] / e["close"] - 1) * 100, 1), "usd": round(usd)}
            e["price"] = b[-1][4]
        e["mcap"] = round(e["shares"] * e["price"], 2) if e["shares"] else ""


def shelf(recs, day):
    os.makedirs("site/m", exist_ok=True)
    for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        dump(f"site/m/{c}.json", {"day": day.isoformat(), "s": {s: e for s, e in recs.items() if s[0] == c}})


def unshelf(day):
    """يرجع بيانات آخر جلسة من الموقع نفسه بدل ما يحسبها من جديد"""
    out = {}
    if "/" not in REPO:
        return None
    for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        try:
            j = undo(get(f"https://{REPO.split('/')[0].lower()}.github.io/{REPO.split('/')[1]}/m/{c}.json", None, None, 0, True))
        except Exception as e:
            print("shelf:", type(e).__name__)
            return None
        if not j or j.get("day") != day.isoformat():
            return None
        out.update(j["s"])
    return out


def pick_ertikaz(recs, day, names, sec, sp, always):
    cand = [dict(e) for s, e in recs.items() if s in always or (e["rsi"] != "" and e["rsi"] < 35 and PRICE[0] / 2 <= e["price"] <= PRICE[1]
            and e["avg"] * e["price"] >= 50_000 and 1 - e["low52"] / e["sup"] <= 0.155)]
    cand = [e for e in cand if e["mcap"] == "" or MCAP[0] <= e["mcap"] <= MCAP[1] or e["sym"] in always]
    cand.sort(key=lambda e: (e["sym"] not in always, -stage(e), -stage(e, count=True), e["rsi"]))
    print("ertikaz candidates:", len(cand))
    cand = cand[:300]
    sec.tell([e["sym"] for e in cand], day)
    left = 120
    for e in cand:
        s = e["sym"]
        if e["mcap"] == "" and left and not names.get(s, "").endswith("|ADR"):
            left -= 1
            n = sec.shares(s, sp)
            if n:
                e.update(shares=round(n / 1e6, 3), mcap=round(n * e["price"] / 1e6, 2))
    cand = [e for e in cand if e["mcap"] == "" or MCAP[0] <= e["mcap"] <= MCAP[1] or e["sym"] in always]
    for k, e in enumerate(cand):
        o = sec.offer(e["sym"], day) if k < 80 or e["sym"] in sec.told else None
        if o is not None:
            e.update(off="yes" if o else "no", offInfo=o or None)
        e["st"] = stage(e)
        e["pre"] = stage({**e, "off": "no"}) if e["off"] == "yes" else e["st"]
        if e["sym"] in recs:                  # نفس النتيجة تطلع في الفحص
            recs[e["sym"]].update({k: e[k] for k in ("off", "offInfo", "shares", "mcap")})
    good = sorted((e for e in cand if e["st"]), key=lambda e: (e["sym"] not in always, -e["st"], -stage(e, count=True), e["rsi"]))[:40]
    bad = sorted((e for e in cand if not e["st"] and (e["pre"] >= 3 or e["sym"] in always)), key=lambda e: -e["pre"])[:15]
    return good + bad


def premarket(day, pm, D, names, sec, sp, sh, st, live, hist):
    rows = session_rows(day, pm, D, names)
    top, off = [], 0
    sec.tell([r["s"] for r in pick(rows)[:60]] + ([r["s"] for r in sorted(rows, key=lambda r: -r["usd"])[:15]] if live else []), day)
    seen = min(now() - timedelta(minutes=16), at(day, "09:30")).strftime("%H:%M") if live else "09:15"
    for r in pick(rows)[:60]:
        o = sec.offer(r["s"], day)
        if o:
            off += 1
            continue
        r["off"] = None if o is None else 0
        top.append(checks(r, [x for x in hist.get(r["s"], []) if x[0] < day]))
    top = sorted(top, key=lambda r: (-sum(r["ck"]), -r["usd"]))[:30]
    act = [dict(r) for r in sorted(rows, key=lambda r: -r["usd"])[:15]]
    if live:
        nw = news([r["s"] for r in top] + [r["s"] for r in act], day)
        for r in act:
            o = sec.offer(r["s"], day) if r["p"] <= PRICE[1] else None
            r["offInfo"] = o or None
        for r in top + act:
            r["news"] = nw.get(r["s"])
            r["short"] = None if sh is None else sh.get(r["s"], 0)
        for r in top:
            n = None if names.get(r["s"], "").endswith("|ADR") else sec.shares(r["s"], sp)
            r["mc"] = round(n * r["p"] / 1e6, 1) if n else None
    old = {x["s"]: x for x in st["picks"].get(day.isoformat(), [])}
    for r in top:
        x = old.setdefault(r["s"], {"s": r["s"], "p0": r["p"], "chg0": r["chg"], "t0": seen})
        x["k"] = sum(r["ck"])
        r["first"] = [x["p0"], x["t0"]]
    st["picks"][day.isoformat()] = list(old.values())
    return top, act, off


def pace(op, cl):
    """كم المفروض انتداول من حجم اليوم لين الحين، تقريبًا (أول الجلسة أثقل من نصها)"""
    done = (min(cl, now() - timedelta(minutes=16)) - op) / (cl - op)
    return max(done, 0.01) ** 0.75


def breakout(r, b, hist, lv):
    """اختراق أعلى سعر في آخر 20 جلسة مع زخم. يرجع None إذا ما ينطبق"""
    peak = max(x[2] for x in hist[-PEAK_DAYS:])
    p = r["p"]
    if not (p > peak and p >= r["vw"] and p >= r["hi"] * 0.9):
        return None
    past = rsi([x[4] for x in hist])[-20:]
    wall = max((z[1] for z in lv if r["prev"] < z[0] < p), default=0)
    return {"peak": r4(peak), "low_rsi": round(min(past), 1), "wall": wall,
            "ck": [int(r["rv"] >= 2 * LIVE_RV), int(len(b) >= 3 and all(x[4] > peak for x in b[-3:])), int(wall >= 3),
                   int(r["room"] is None or r["room"] >= 10), int(min(past) <= LIVE_RSI)]}


def bounce(r, b, hist, lv):
    """محافظ على دعم يومي و RSI منخفض. يرجع None إذا ما ينطبق"""
    p = r["p"]
    near = [z for z in lv if z[1] >= 2 and z[0] <= p <= z[0] * NEAR_SUP]
    if r["rsi"] > LIVE_RSI or not near:
        return None
    z = max(near, key=lambda x: (x[1], x[0]))
    held = 0
    for x in reversed(hist):
        if x[4] < z[0]:
            break
        held += 1
    return {"sup": z, "held": held,
            "ck": [int(r["rv"] >= 2 * LIVE_RV), int(z[1] >= 3), int(min(x[3] for x in b) >= z[0] * 0.98), int(p >= r["vw"]),
                   int(r["room"] is None or r["room"] >= 10)]}


def market(day, ses, D, names, sec, sp, sh, st, op, cl):
    """وقت السوق: قائمة اختراق وقائمة دعم، والأكثر سيولة، ونتيجة أسهم البري"""
    rows, k, cand = session_rows(day, ses, D, names), pace(op, cl), []
    for r in rows:
        r["rv"] = round(r["rv"] / k, 1)
        r["op"] = round((r["p"] / ses[r["s"]][0][1] - 1) * 100, 1)
        old = [x for x in D[r["s"]] if x[0] < day]
        if not (LIVE_PRICE[0] <= r["p"] <= LIVE_PRICE[1] and r["usd"] >= LIVE_USD and r["rv"] >= LIVE_RV) or len(old) < 30:
            continue
        # فرز مبدئي على 75 يوم، والحساب الدقيق تحت على سنة كاملة
        if r["p"] > max(x[2] for x in old[-PEAK_DAYS:]) or rsi([x[4] for x in old] + [r["p"]])[-1] <= LIVE_RSI + 10:
            cand.append(r)
    hist, found = year([r["s"] for r in cand], day), {"brk": [], "sup": []}
    for r in cand:
        h = [x for x in hist.get(r["s"], []) if x[0] < day]
        if len(h) < 30:
            continue
        lv = zones(h)
        r.update(sr=levels(h, r["p"]), best=strongest(lv, r["p"]), rsi=round(rsi([x[4] for x in h] + [r["p"]])[-1], 1))
        up = r["sr"]["r"]
        r["room"] = round((up[0][0] / r["p"] - 1) * 100, 1) if up else None
        for name, f in (("brk", breakout), ("sup", bounce)):
            x = f(r, ses[r["s"]], h, lv)
            if x:
                found[name].append({**r, **x})
                break
    act = [dict(r) for r in sorted(rows, key=lambda r: -r["usd"])[:15]]
    order = lambda r: (-sum(r["ck"]), -r["rv"])
    found = {n: sorted(v, key=order)[:50] for n, v in found.items()}
    sec.tell([r["s"] for v in found.values() for r in v] + [r["s"] for r in act], day)
    off = 0
    for n, v in found.items():
        keep = []
        for r in v:
            o = sec.offer(r["s"], day)
            if o:
                off += 1
                continue
            r["off"] = None if o is None else 0
            keep.append(r)
        found[n] = keep[:20]
    for r in act:
        r["offInfo"] = (sec.offer(r["s"], day) if r["p"] <= PRICE[1] else None) or None
    top = found["brk"] + found["sup"]
    nw = news([r["s"] for r in top], day)
    for r in top:
        n = None if names.get(r["s"], "").endswith("|ADR") else sec.shares(r["s"], sp)
        r.update(news=nw.get(r["s"]), short=None if sh is None else sh.get(r["s"], 0), mc=round(n * r["p"] / 1e6, 1) if n else None)
    was = []
    for x in st["picks"].get(day.isoformat(), []):
        b = ses.get(x["s"])
        if b and b[0][1]:
            was.append({"s": x["s"], "chg0": x["chg0"], "o": b[0][1], "h": max(y[2] for y in b), "c": b[-1][4]})
    was.sort(key=lambda x: -(x["h"] / x["o"]))
    print("live: brk", len(found["brk"]), "sup", len(found["sup"]), "off", off, "of", len(cand))
    return {**found, "act": act, "off": off, "was": was}


def results(day, D, st):
    out = []
    for x in st["picks"].get(day.isoformat(), []):
        b = next((b for b in D.get(x["s"], []) if b[0] == day), None)
        if b and b[1]:
            out.append({"d": day.isoformat(), "s": x["s"], "k": x["k"], "p0": x["p0"], "chg0": x["chg0"], "o": b[1], "h": b[2], "l": b[3], "c": b[4]})
    st["hist"] = [h for h in st["hist"] if h["d"] != day.isoformat()] + out
    st["hist"] = [h for h in st["hist"] if h["d"] >= (day - timedelta(days=90)).isoformat()]
    return sorted(out, key=lambda x: -(x["h"] / x["o"]))


def main():
    t, auto = now(), os.environ.get("GITHUB_EVENT_NAME") == "schedule"
    cal = calendar(t.date())
    today = t.date()
    skip = False
    if today in cal:
        op, cl = at(today, cal[today][0]), at(today, cal[today][1])
        if t < at(today, "04:20"):
            mode = "post"
        elif t < op + timedelta(minutes=20):   # الأسعار متأخرة 16 دقيقة
            mode = "pre"
        elif t < cl + timedelta(minutes=17):
            mode = "live"
        else:
            mode = "post"
    else:
        mode, skip = "post", auto
    if skip:
        print("عطلة، ما فيه شي أسويه")
        if os.environ.get("GITHUB_OUTPUT"):
            open(os.environ["GITHUB_OUTPUT"], "a").write("skip=true\n")
        return
    past = sorted(d for d in cal if d < today)
    day = today if mode in ("pre", "live") or (today in cal and t >= at(today, cal[today][1]) + timedelta(minutes=17)) else past[-1]
    print("mode", mode, "day", day)

    st = load("state.json")
    for k, v in {"picks": {}, "hist": [], "sec": {}, "data": {}}.items():
        st.setdefault(k, v)
    out = st["data"]
    names = universe()
    always = set()
    if os.path.exists("symbols.txt"):
        always = {x.strip().upper() for x in open("symbols.txt", encoding="utf-8") if re.fullmatch(r"\s*[A-Za-z.]{1,6}\s*", x)}
    print("universe", len(names), "always", len(always))
    sec, sp, sh = Sec(st["sec"]), splits(day), shorts()
    base_day = day if mode == "post" else past[-1]
    recs = unshelf(base_day) if mode != "post" else None
    if not recs:
        sec.bulk(base_day)
        recs = build(base_day, names, sec, sp, sh)
    print("market", len(recs))
    D = daily(names, day - timedelta(days=75), day)
    for s in list(D):                           # رموز وقفت أو بدون تاريخ
        if len(D[s]) < 6:
            del D[s]
    o_c = lambda d: (at(d, cal[d][0]), at(d, cal[d][1]))

    if mode == "pre":
        pm = window(day, at(day, "04:00"), o_c(day)[0], list(D))
        hist = year([r["s"] for r in pick(session_rows(day, pm, D, names))[:60]], day)
        top, act, off = premarket(day, pm, D, names, sec, sp, sh, st, True, hist)
        out["pre"] = {"day": day.isoformat(), "till": iso(min(o_c(day)[0], now() - timedelta(minutes=16))), "list": top, "act": act, "off": off}
        refresh(recs, sh, pm)
        out["auto"] = pick_ertikaz(recs, day, names, sec, sp, always)
        ntfy("البري: أسهم مرتفعة بسيولة", [f"{r['s']} {r['p']}$ +{r['chg']}% سيولة {r['usd'] / 1e6:.1f}M تحقق {sum(r['ck'])}/5" for r in top[:6]])
    elif mode == "live":
        op, cl = o_c(day)
        ses = window(day, op, cl, list(D))
        out["live"] = {"day": day.isoformat(), "till": iso(min(cl, now() - timedelta(minutes=16))), **market(day, ses, D, names, sec, sp, sh, st, op, cl)}
        refresh(recs, sh, ses)
        out["auto"] = pick_ertikaz(recs, day, names, sec, sp, always)
    else:
        done = {h["d"] for h in st["hist"]}
        days = [d for d in sorted(cal) if d <= day]
        days = [day] if st["hist"] else days[-BACKFILL:]
        P = {}
        for d in days:
            if d.isoformat() not in st["picks"]:
                P[d] = window(d, at(d, "04:00"), at(d, "09:15") if o_c(d)[0] > at(d, "09:15") else o_c(d)[0], list(D))
        need = {r["s"] for d, pm in P.items() for r in pick(session_rows(d, pm, D, names))[:60]}
        hist = year(need, day)
        for d, pm in P.items():
            top, act, off = premarket(d, pm, D, names, sec, sp, sh, st, d == day, hist)
            if d == day:
                out["pre"] = {"day": d.isoformat(), "till": iso(at(d, "09:15")), "list": top, "act": act, "off": off}
        for d in days:
            if d.isoformat() not in done or d == day:
                res = results(d, D, st)
        out["res"] = {"day": day.isoformat(), "list": res}
        close = o_c(day)[1]
        ah = window(day, close, close + timedelta(hours=4), list(D))
        rows = session_rows(day + timedelta(days=1), ah, D, names)
        rows = sorted((r for r in rows if r["chg"] >= 5 and r["usd"] >= 200_000 and r["p"] <= PRICE[1]), key=lambda r: -r["usd"])[:20]
        nw = news([r["s"] for r in rows], day)
        for r in rows:
            r.update(offInfo=sec.offer(r["s"], day) or None, news=nw.get(r["s"]))
        out["ah"] = {"day": day.isoformat(), "till": iso(min(close + timedelta(hours=4), now() - timedelta(minutes=16))), "list": [r for r in rows if not r["offInfo"]][:15]}
        refresh(recs, sh)
        out["auto"] = pick_ertikaz(recs, day, names, sec, sp, always)
        ntfy("بعد الإغلاق", [f"{x['s']} من الافتتاح: أعلى +{(x['h'] / x['o'] - 1) * 100:.0f}%، إغلاق {(x['c'] / x['o'] - 1) * 100:+.0f}%" for x in out["res"]["list"][:5]]
             + [f"ارتكاز مكتمل الشروط: {e['sym']} {e['price']}$" for e in out["auto"] if e["st"] == 5][:5])

    st["picks"] = {k: v for k, v in st["picks"].items() if k >= (day - timedelta(days=20)).isoformat()}
    out.update(v=1, at=iso(now()), mode=mode, sec=sec.ok, stat=stats(st["hist"]), notes=sorted(set(NOTES)))
    dump("state.json", st)
    os.makedirs("site", exist_ok=True)
    dump("site/data.json", out)
    shelf(recs, base_day)
    shutil.copy("index.html", "site/index.html")
    print("done: pre", len(out.get("pre", {}).get("list", [])), "auto", len(out.get("auto", [])), "hist", len(st["hist"]))


if __name__ == "__main__":
    main()
