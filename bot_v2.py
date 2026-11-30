import os, json, time, requests
from datetime import datetime, timezone, timedelta

TWELVE_API_KEY = os.environ["TWELVE_API_KEY"]
TG_TOKEN = os.environ["TG_TOKEN"]
TG_CHAT_ID = os.environ["TG_CHAT_ID"]

SYMBOLS = ["EUR/USD", "GBP/USD", "XAU/USD"]
INTERVAL = "15min"
MAX_HOLD = 96
SWING_LEN = 3
SWEEP_LOOKBACK = 20
REQUIRE_FVG = True
RR = 2.0
SL_BUFFER_PCT = 0.0002
NEWS_BUFFER_MIN = 30
STATE_FILE = "state2.json"


def get_candles(symbol):
    r = requests.get("https://api.twelvedata.com/time_series", params={
        "symbol": symbol, "interval": INTERVAL, "outputsize": 200,
        "order": "asc", "timezone": "UTC", "apikey": TWELVE_API_KEY}, timeout=20)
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


def load_news():
    try:
        data = requests.get(
            "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
            timeout=20).json()
        return [(e["country"], datetime.fromisoformat(e["date"]), e["title"])
                for e in data if e.get("impact") == "High"]
    except Exception as ex:
        print("news error:", ex)
        return []


def news_blocked(symbol, events):
    cur = set(symbol.replace("/", " ").split())
    now = datetime.now(timezone.utc)
    buf = timedelta(minutes=NEWS_BUFFER_MIN)
    for country, t, title in events:
        if country in cur and abs(t - now) <= buf:
            return title
    return None


def tg(msg):
    requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                  data={"chat_id": TG_CHAT_ID, "text": msg}, timeout=20)


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f), False
    except Exception:
        return {"sent": {}, "open": [],
                "stats": {"w": 0, "l": 0, "t": 0, "r": 0.0}}, True


def tally(state):
    s = state["stats"]
    return f"\nTotal: {s['w']}W / {s['l']}L / {s['t']}T, net {s['r']:+.1f}R"


def check_trade(t, times, h, l, c):
    risk = abs(t["entry"] - t["sl"])
    k = 0
    for j in range(len(c) - 1):
        if times[j] <= t["bar"]:
            continue
        k += 1
        if t["side"] == "BUY":
            hit_sl = l[j] <= t["sl"]
            hit_tp = h[j] >= t["tp"]
        else:
            hit_sl = h[j] >= t["sl"]
            hit_tp = l[j] <= t["tp"]
        if hit_sl:
            return -1.0, "SL"
        if hit_tp:
            return RR, "TP"
        if k >= MAX_HOLD:
            move = (c[j] - t["entry"]) if t["side"] == "BUY" else (t["entry"] - c[j])
            return move / risk, "TIME"
    return None


def record(state, r, kind):
    s = state["stats"]
    if kind == "TP":
        s["w"] += 1
    elif kind == "SL":
        s["l"] += 1
    else:
        s["t"] += 1
    s["r"] += r


def result_msg(t, r, kind, state):
    icon = {"TP": "✅", "SL": "❌", "TIME": "⏱"}[kind]
    word = {"TP": "TP hit", "SL": "SL hit", "TIME": "closed after 24h"}[kind]
    return (f"{icon} {t['sym']} {t['side']}: {word} ({r:+.2f}R)\n"
            f"Entry {t['entry']:.5f}  SL {t['sl']:.5f}  TP {t['tp']:.5f}"
            + tally(state))


def main():
    state, first = load_state()
    if os.environ.get("MANUAL") == "1":
        tg("Cloud bot v2 OK" + tally(state))
    events = load_news()
    for sym in SYMBOLS:
        try:
            times, h, l, c = get_candles(sym)

            still = []
            for t in state["open"]:
                if t["sym"] != sym:
                    still.append(t)
                    continue
                res = check_trade(t, times, h, l, c)
                if res is None:
                    still.append(t)
                else:
                    r, kind = res
                    record(state, r, kind)
                    tg(result_msg(t, r, kind, state))
            state["open"] = still

            sig = detect(h, l, c)
            if sig:
                bar = times[-2]
                if state["sent"].get(sym) != bar:
                    if first:
                        state["sent"][sym] = bar
                    else:
                        blocked = news_blocked(sym, events)
                        if blocked:
                            print(sym, "skipped, news:", blocked)
                        else:
                            side, entry, sl, tp = sig
                            state["sent"][sym] = bar
                            state["open"].append({
                                "sym": sym, "side": side, "entry": entry,
                                "sl": sl, "tp": tp, "bar": bar})
                            tg(f"{sym} {side} ({INTERVAL})\nEntry: {entry:.5f}\n"
                               f"SL: {sl:.5f}\nTP: {tp:.5f}\nRR: 1:{RR}")
                            print(sym, side, bar)
        except Exception as ex:
            print(sym, "error:", ex)
        time.sleep(8)

    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


main()
