import os, time, requests

KEY = os.environ["TWELVE_API_KEY"]
TG_TOKEN = os.environ["TG_TOKEN"]
TG_CHAT_ID = os.environ["TG_CHAT_ID"]

SYMBOLS = ["EUR/USD", "GBP/USD", "XAU/USD", "QQQ", "AUD/USD", "USD/CAD"]
INTERVAL = "4h"
MAX_HOLD = 30
WAIT = 12
RRS = [2.0, 3.0]
SWING_LEN = 3
SWEEP_LOOKBACK = 20
SL_BUFFER_PCT = 0.0002
COST_PCT = 0.0001
WARMUP = 250
EMA_LEN = 200
SPLIT = 0.6


def get_candles(symbol):
    for attempt in range(4):
        r = requests.get("https://api.twelvedata.com/time_series", params={
            "symbol": symbol, "interval": INTERVAL, "outputsize": 5000,
            "order": "asc", "timezone": "UTC", "apikey": KEY}, timeout=60)
        data = r.json()
        if "values" in data:
            v = data["values"]
            return ([float(x["high"]) for x in v],
                    [float(x["low"]) for x in v],
                    [float(x["close"]) for x in v])
        if data.get("code") == 429:
            time.sleep(65)
            continue
        raise RuntimeError(str(data)[:200])
    raise RuntimeError("rate limit, gave up")


def is_swing_high(h, j):
    L = SWING_LEN
    if j - L < 0 or j + L >= len(h):
        return False
    return all(not (h[j-m] > h[j] or h[j+m] >= h[j]) for m in range(1, L+1))


def is_swing_low(l, j):
    L = SWING_LEN
    if j - L < 0 or j + L >= len(l):
        return False
    return all(not (l[j-m] < l[j] or l[j+m] <= l[j]) for m in range(1, L+1))


def prior_swing_low(l, k):
    for a in range(k - SWING_LEN - 1, max(SWING_LEN, k - 80) - 1, -1):
        if is_swing_low(l, a):
            return l[a]
    return None


def prior_swing_high(h, k):
    for a in range(k - SWING_LEN - 1, max(SWING_LEN, k - 80) - 1, -1):
        if is_swing_high(h, a):
            return h[a]
    return None


def detect(h, l, c):
    i = len(c) - 2
    for k in range(i - 2, max(i - SWEEP_LOOKBACK, 1) - 1, -1):
        lvl = prior_swing_low(l, k)
        if lvl is not None and l[k] < lvl < c[k]:
            H = max(h[k+1:i])
            if c[i] > H:
                ms = [m for m in range(max(0, k-1), i-1) if l[m+2] > h[m]]
                if ms:
                    m = ms[-1]
                    entry = (l[m+2] + h[m]) / 2
                    sl = min(l[k:i+1]) - c[i] * SL_BUFFER_PCT
                    if sl < entry < c[i]:
                        return "BUY", entry, sl
        lvl = prior_swing_high(h, k)
        if lvl is not None and h[k] > lvl > c[k]:
            Lw = min(l[k+1:i])
            if c[i] < Lw:
                ms = [m for m in range(max(0, k-1), i-1) if h[m+2] < l[m]]
                if ms:
                    m = ms[-1]
                    entry = (l[m] + h[m+2]) / 2
                    sl = max(h[k:i+1]) + c[i] * SL_BUFFER_PCT
                    if c[i] < entry < sl:
                        return "SELL", entry, sl
    return None


def make_ema(c, n):
    a = 2.0 / (n + 1)
    out = [c[0]]
    for x in c[1:]:
        out.append(out[-1] + a * (x - out[-1]))
    return out


def find_signals(h, l, c):
    sigs = {}
    for i in range(WARMUP, len(c) - 1):
        s = max(0, i - 150)
        sg = detect(h[s:i+2], l[s:i+2], c[s:i+2])
        if sg:
            sigs[i] = sg
    return sigs


def simulate(sigs, h, l, c, ema, rr, use_trend, stats):
    res = []
    n = len(c)
    last = -1
    for i in sorted(sigs):
        if i <= last:
            continue
        side, entry, sl = sigs[i]
        if use_trend:
            if (side == "BUY" and c[i] <= ema[i]) or (side == "SELL" and c[i] >= ema[i]):
                continue
        risk = abs(entry - sl)
        if risk <= 0:
            continue
        stats["orders"] += 1
        fill = None
        for j in range(i + 1, min(i + WAIT, n - 1) + 1):
            if (side == "BUY" and l[j] <= entry) or (side == "SELL" and h[j] >= entry):
                fill = j
                break
        if fill is None:
            last = i + WAIT
            continue
        if fill >= n - 1:
            continue
        stats["fills"] += 1
        tp = entry + rr * risk if side == "BUY" else entry - rr * risk
        cost = entry * COST_PCT / risk
        if (side == "BUY" and l[fill] <= sl) or (side == "SELL" and h[fill] >= sl):
            r = -1.0
            j = fill
        else:
            end = min(fill + MAX_HOLD, n - 1)
            r = None
            j = fill + 1
            while j <= end:
                if side == "BUY":
                    hit_sl = l[j] <= sl
                    hit_tp = h[j] >= tp
                else:
                    hit_sl = h[j] >= sl
                    hit_tp = l[j] <= tp
                if hit_sl:
                    r = -1.0
                    break
                if hit_tp:
                    r = rr
                    break
                j += 1
            if r is None:
                j = end
                move = (c[j] - entry) if side == "BUY" else (entry - c[j])
                r = move / risk
        res.append((i / n, r - cost))
        last = j
    return res


def avg(x):
    return sum(x) / len(x) if x else 0.0


def fmt(label, tr):
    if not tr:
        return f"{label}: 0 tr"
    a = [r for f, r in tr]
    e = [r for f, r in tr if f < SPLIT]
    lt = [r for f, r in tr if f >= SPLIT]
    w = sum(1 for r in a if r > 0) / len(a) * 100
    return f"{label}: {len(a)}tr w{w:.0f}% {avg(a):+.2f}R (e{avg(e):+.2f} l{avg(lt):+.2f})"


def tg(msg):
    requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                  data={"chat_id": TG_CHAT_ID, "text": msg}, timeout=20)


per = {}
stats = {}
errors = []
for sym in SYMBOLS:
    try:
        h, l, c = get_candles(sym)
        ema = make_ema(c, EMA_LEN)
        sigs = find_signals(h, l, c)
        for rr in RRS:
            for name, ut in (("base", False), ("trend", True)):
                st = stats.setdefault((rr, name), {"orders": 0, "fills": 0})
                per[(sym, rr, name)] = simulate(sigs, h, l, c, ema, rr, ut, st)
        print(sym, "done")
    except Exception as ex:
        errors.append(f"{sym} error: {ex}")
    time.sleep(15)

lines = []
pos = 0
for sym in SYMBOLS:
    tr = per.get((sym, 2.0, "trend"), [])
    lines.append(fmt(f"{sym} RR2 trend", tr))
    if tr and avg([r for f, r in tr]) > 0:
        pos += 1
lines.append("--- ALL PAIRS ---")
allp = {}
for rr in RRS:
    for name in ("base", "trend"):
        tot = []
        for sym in SYMBOLS:
            tot += per.get((sym, rr, name), [])
        allp[(rr, name)] = tot
        s = stats.get((rr, name), {"orders": 0, "fills": 0})
        lines.append(fmt(f"ALL RR{rr:g} {name}", tot) + f" [fill {s['fills']}/{s['orders']}]")

prim = allp.get((2.0, "trend"), [])
a = [r for f, r in prim]
e = [r for f, r in prim if f < SPLIT]
lt = [r for f, r in prim if f >= SPLIT]
ok = (len(a) >= 150 and avg(a) >= 0.15 and avg(e) > 0 and avg(lt) > 0 and pos >= 4)
lines.append(f"Pairs positive (RR2 trend): {pos}/{len(SYMBOLS)}")
lines.append("RULE: " + ("PASS" if ok else "FAIL"))
msg = "BACKTEST 5 (H4 FVG retest, e=early l=late)\n" + "\n".join(lines) + "\n" + "\n".join(errors)
print(msg)
tg(msg)
