import os, time, requests

KEY = os.environ["TWELVE_API_KEY"]
TG_TOKEN = os.environ["TG_TOKEN"]
TG_CHAT_ID = os.environ["TG_CHAT_ID"]

SYMBOLS = ["EUR/USD", "GBP/USD", "XAU/USD"]
INTERVAL = "15min"
SWING_LEN = 3
SWEEP_LOOKBACK = 20
REQUIRE_FVG = True
RR = 2.0
SL_BUFFER_PCT = 0.0002
COST_PCT = 0.0001
MAX_HOLD = 96
WARMUP = 250
EMA_LEN = 200
SESSION_START = 7
SESSION_END = 17
SPLIT = 0.6


def get_candles(symbol):
    r = requests.get("https://api.twelvedata.com/time_series", params={
        "symbol": symbol, "interval": INTERVAL, "outputsize": 5000,
        "order": "asc", "timezone": "UTC", "apikey": KEY}, timeout=60)
    data = r.json()
    if "values" not in data:
        raise RuntimeError(str(data)[:200])
    v = data["values"]
    return ([x["datetime"] for x in v],
            [float(x["high"]) for x in v],
            [float(x["low"]) for x in v],
            [float(x["close"]) for x in v])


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
                    sl = min(l[k:i+1]) - c[i] * SL_BUFFER_PCT
                    return "BUY", c[i], sl, c[i] + RR * (c[i] - sl)
        lvl = prior_swing_high(h, k)
        if lvl is not None and h[k] > lvl > c[k]:
            Lw = min(l[k+1:i])
            if c[i] < Lw:
                fvg = (not REQUIRE_FVG) or any(
                    h[m+2] < l[m] for m in range(max(0, k-1), i-1))
                if fvg:
                    sl = max(h[k:i+1]) + c[i] * SL_BUFFER_PCT
                    return "SELL", c[i], sl, c[i] - RR * (sl - c[i])
    return None


def make_ema(c, n):
    a = 2.0 / (n + 1)
    out = [c[0]]
    for x in c[1:]:
        out.append(out[-1] + a * (x - out[-1]))
    return out


def run(h, l, c, times, ema, cache, use_trend, use_session):
    res = []
    n = len(c)
    i = WARMUP
    while i < n - 1:
        if i not in cache:
            s = max(0, i - 150)
            cache[i] = detect(h[s:i+2], l[s:i+2], c[s:i+2])
        sig = cache[i]
        if sig and use_trend:
            if (sig[0] == "BUY" and c[i] <= ema[i]) or (sig[0] == "SELL" and c[i] >= ema[i]):
                sig = None
        if sig and use_session:
            hr = int(times[i][11:13])
            if not (SESSION_START <= hr < SESSION_END):
                sig = None
        if not sig:
            i += 1
            continue
        side, entry, sl, tp = sig
        risk = abs(entry - sl)
        if risk <= 0:
            i += 1
            continue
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
                r = RR
                break
            j += 1
        if r is None:
            j = end
            move = (c[j] - entry) if side == "BUY" else (entry - c[j])
            r = move / risk
        res.append((i / n, r - cost))
        i = j + 1
    return res


def st(tr):
    if not tr:
        return "0 trades"
    n = len(tr)
    w = sum(1 for t in tr if t > 0)
    tot = sum(tr)
    return f"{n} tr, win {w/n*100:.0f}%, avg {tot/n:+.2f}R"


def tg(msg):
    requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                  data={"chat_id": TG_CHAT_ID, "text": msg}, timeout=20)


VARIANTS = [("A base", False, False), ("B trend", True, False),
            ("C session", False, True), ("D both", True, True)]
results = {v[0]: [] for v in VARIANTS}
errors = []

for sym in SYMBOLS:
    try:
        times, h, l, c = get_candles(sym)
        ema = make_ema(c, EMA_LEN)
        cache = {}
        for name, ut, us in VARIANTS:
            results[name] += run(h, l, c, times, ema, cache, ut, us)
        print(sym, "done")
    except Exception as ex:
        errors.append(f"{sym} error: {ex}")
    time.sleep(10)

lines = []
for name, ut, us in VARIANTS:
    tr = results[name]
    allr = [r for f, r in tr]
    early = [r for f, r in tr if f < SPLIT]
    late = [r for f, r in tr if f >= SPLIT]
    lines.append(f"{name}\n ALL: {st(allr)}\n early: {st(early)}\n late: {st(late)}")
msg = "BACKTEST 2 (3 pairs, no news filter)\n" + "\n".join(lines) + "\n" + "\n".join(errors)
print(msg)
tg(msg)
