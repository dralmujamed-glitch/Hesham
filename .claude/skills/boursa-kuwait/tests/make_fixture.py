"""Synthetic Yahoo-format KFH.KW charts (fils, Kuwait hours) for offline tests. Not real prices."""
import json, random, datetime as dt, sys, os
out = sys.argv[1]; rnd = random.Random(7)
KW = dt.timezone(dt.timedelta(hours=3))
def days(end, n):
    d, res = end, []
    while len(res) < n:
        if d.weekday() in (6, 0, 1, 2, 3): res.append(d)
        d -= dt.timedelta(days=1)
    return sorted(res)
def chart(ts, o, h, l, c, v):
    return {"chart": {"result": [{"meta": {"currency": "KWF", "symbol": "KFH.KW", "exchangeTimezoneName": "Asia/Kuwait", "gmtoffset": 10800},
            "timestamp": ts, "indicators": {"quote": [{"open": o, "high": h, "low": l, "close": c, "volume": v}]}}], "error": None}}
end = dt.date(2026, 11, 5)
# 5-minute bars: 9:00..12:35 (44 bars) for 60 sessions
T, O, H, L, C, V = [], [], [], [], [], []
p = 760.0
for d in days(end, 60):
    for k in range(44):
        t = dt.datetime.combine(d, dt.time(9, 0), KW) + dt.timedelta(minutes=5 * k)
        o = p
        drift = 0.0
        if d == end and 4 <= k <= 8: drift = 0.004   # breakout after the opening range on the last day
        c = round(o * (1 + drift + rnd.gauss(0, 0.0025)))
        h = max(o, c) + rnd.choice([0, 1, 2]); l = min(o, c) - rnd.choice([0, 1, 2])
        T.append(int(t.timestamp())); O.append(o); H.append(h); L.append(l); C.append(c); V.append(rnd.randint(200000, 900000))
        p = c
json.dump(chart(T, O, H, L, C, V), open(os.path.join(out, "KFH.KW-60d5m.json"), "w"))
# daily closes: 125 sessions, a rally into the last day
T, O, H, L, C, V = [], [], [], [], [], []
p = 700.0
ds = days(end, 125)
for i, d in enumerate(ds):
    o = p; c = round(o * (1 + rnd.gauss(0.0008, 0.009) + (0.02 if i == len(ds) - 1 else 0)))
    T.append(int(dt.datetime.combine(d, dt.time(9, 0), KW).timestamp())); O.append(o); H.append(max(o, c) + 3); L.append(min(o, c) - 3); C.append(c); V.append(rnd.randint(8_000_000, 20_000_000))
    p = c
json.dump(chart(T, O, H, L, C, V), open(os.path.join(out, "KFH.KW-6mo1d.json"), "w"))
print("ok")
