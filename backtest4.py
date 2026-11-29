import os, time, requests

KEY = os.environ["TWELVE_API_KEY"]
TG_TOKEN = os.environ["TG_TOKEN"]
TG_CHAT_ID = os.environ["TG_CHAT_ID"]

SYMBOLS = ["EUR/USD", "GBP/USD", "XAU/USD", "USD/JPY", "AUD/USD", "USD/CAD"]
INTERVAL = "4h"
MAX_HOLD = 30
RRS = [2.0, 3.0]
SWING_LEN = 3
SWEEP_LOOKBACK = 20
REQUIRE_FVG = True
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
                fvg = (not REQUIRE_FVG) or any(
                    l[m+2] > h[m] for m in range(max(0, k-1), i-1))
                if fvg:
                    return "BUY", c[i], min(l[k:i+1]) - c[i] * SL_BUFFER_PCT
        lvl = prior_swing_high(h, k)
        if lvl is not None and h[k] > lvl > c[k]:
            Lw = min(l[k+1:i])
            if c[i] < Lw:
                fvg = (not REQUIRE_FVG) or any(
                    h[m+2] < l[m] for m in range(max(0, k-1), i-1))
                if fvg:
                    return "SELL", c[i], max(h[k:i+1]) + c[i] * SL_BUFFER_PCT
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


def simulate(sigs, h, l, c, ema, rr, use_trend):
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
        tp = entry + rr * risk if side == "BUY" else entry - rr * risk
        cost = entry * COST_PCT / risk
        end = min(i + MAX_HOLD, n - 1)
        r = None
        j = i + 1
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
errors = []
for sym in SYMBOLS:
    try:
        h, l, c = get_candles(sym)
        ema = make_ema(c, EMA_LEN)
        sigs = find_signals(h, l, c)
        for rr in RRS:
            for name, ut in (("base", False), ("trend", True)):
                per[(sym, rr, name)] = simulate(sigs, h, l, c, ema, rr, ut)
        print(sym, "done")
    except Exception as ex:
        errors.append(f"{sym} error: {ex}")
    time.sleep(15)

lines = []
for sym in SYMBOLS:
    for rr in RRS:
        if (sym, rr, "trend") in per:
            lines.append(fmt(f"{sym} RR{rr:g} trend", per[(sym, rr, "trend")]))
lines.append("--- ALL PAIRS ---")
for rr in RRS:
    for name in ("base", "trend"):
        tot = []
        for sym in SYMBOLS:
            tot += per.get((sym, rr, name), [])
        lines.append(fmt(f"ALL RR{rr:g} {name}", tot))
msg = "BACKTEST 4 (H4, e=early l=late)\n" + "\n".join(lines) + "\n" + "\n".join(errors)
print(msg)
tg(msg)
