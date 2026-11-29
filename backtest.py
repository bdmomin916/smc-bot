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
WARMUP = 150


def get_candles(symbol):
    r = requests.get("https://api.twelvedata.com/time_series", params={
        "symbol": symbol, "interval": INTERVAL, "outputsize": 5000,
        "order": "asc", "timezone": "UTC", "apikey": KEY}, timeout=60)
    data = r.json()
    if "values" not in data:
        raise RuntimeError(str(data)[:200])
    v = data["values"]
    return ([float(x["high"]) for x in v],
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


def backtest(h, l, c):
    trades = []
    n = len(c)
    i = WARMUP
    while i < n - 1:
        s = max(0, i - 150)
        sig = detect(h[s:i+2], l[s:i+2], c[s:i+2])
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
        trades.append(r - cost)
        i = j + 1
    return trades


def stats(trades):
    if not trades:
        return "no trades"
    n = len(trades)
    wins = sum(1 for t in trades if t > 0)
    total = sum(trades)
    eq = peak = dd = 0.0
    for t in trades:
        eq += t
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return (f"trades {n}, win {wins/n*100:.0f}%, avg {total/n:+.2f}R, "
            f"total {total:+.1f}R, maxDD {dd:.1f}R")


def tg(msg):
    requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                  data={"chat_id": TG_CHAT_ID, "text": msg}, timeout=20)


lines = []
allt = []
for sym in SYMBOLS:
    try:
        h, l, c = get_candles(sym)
        t = backtest(h, l, c)
        allt += t
        lines.append(f"{sym} ({len(c)} candles): {stats(t)}")
    except Exception as ex:
        lines.append(f"{sym} error: {ex}")
    print(lines[-1])
    time.sleep(10)

lines.append("ALL: " + stats(allt))
lines.append("R = risk unit (1R = SL distance). Spread cost included. News filter NOT included.")
tg("BACKTEST RESULT\n" + "\n".join(lines))
