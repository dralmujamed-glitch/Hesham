#!/usr/bin/env python3
"""Boursa Kuwait day-trading tool for the boursa-kuwait skill. Standard library only.

A Kuwait-market adaptation of the trader-* pack (Jakeschincariol/day-trader-skill,
MIT). The US tools assume New York hours (9:30-16:00, Mon-Fri), US dollars and
cents, and they rewrite "KFH.KW" to "KFH-KW" before calling Yahoo. This tool
works in Kuwait time (UTC+3, no daylight saving), on a Sunday-Thursday week,
with prices in fils and money in Kuwaiti dinars, and keeps the ".KW" suffix.

    python3 kw.py status                                   # is Boursa Kuwait open now?
    python3 kw.py scan --symbols KFH.KW,NBK.KW,ZAIN.KW     # daily-close setups
    python3 kw.py entry KFH.KW                             # opening-range breakout, today
    python3 kw.py entry KFH.KW --date 2026-11-05 --at 10:30
    python3 kw.py plan --stop mid --target-r 2             # stop and target from entry.json
    python3 kw.py timemachine                              # 10,000 replays of plan.json
    python3 kw.py size --capital 10000 --max-loss 50       # shares, in KWD
    python3 kw.py shariah --debt 1200 --mcap 9000 --deposits 300 \\
        --nonpermissible-income 2 --revenue 600            # AAOIFI-style ratio screen

Common flags: --offline PATH (a saved Yahoo chart JSON/.json.gz, or a folder of
<SYMBOL>-60d5m.json / <SYMBOL>-6mo1d.json files), --now "YYYY-MM-DD HH:MM"
(Kuwait time), --no-write, --json. Output files go to trader/kw/.

Data: Yahoo Finance v8 chart, free, unofficial, delayed. Kuwaiti stocks are
quoted in fils (currency "KWF": 1 KWD = 1,000 fils). Education and tooling,
not financial advice; this tool never places an order.
"""

import argparse
import datetime as dt
import gzip
import json
import math
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (compatible; boursa-kuwait-skill/1.0)"
HOSTS = ("query2", "query1")
KWT = dt.timezone(dt.timedelta(hours=3), "AST")  # Kuwait: UTC+3 all year
OUT_DIR = os.path.join("trader", "kw")
CONFIG_PATH = os.path.join(OUT_DIR, "config.json")

DEFAULTS = {
    # Boursa Kuwait schedule (verify against boursakuwait.com.kw before relying on it):
    # continuous trading 09:00-12:30, closing auction to 12:40, Sunday-Thursday.
    "open": "09:00",
    "continuous_close": "12:30",
    "close": "12:40",
    "trading_days": [6, 0, 1, 2, 3],      # Python weekday(): Sun=6, Mon=0 .. Thu=3
    "holidays": [],                        # "YYYY-MM-DD"; Islamic holidays follow moon sighting
    "no_entries_after": "12:15",
    "or_minutes": 15,
    # Tick size in fils: [ [price_from_fils, tick_fils], ... ], highest matching row wins.
    "tick_table": [[0, 0.1], [100, 1.0]],
    "capital_kwd": 10000.0,
    "max_loss_kwd": 50.0,
    "position_cap_pct": 25.0,
    "cash_buffer_pct": 10.0,
    "lot": 1,
    "fee_pct": 0.0,
}


class KWError(Exception):
    pass


# ------------------------------------------------------------------ config & time

def load_config():
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH) as f:
                cfg.update(json.load(f))
        except (OSError, ValueError) as e:
            raise KWError("could not read %s: %s" % (CONFIG_PATH, e))
    return cfg


def hm(text):
    h, m = str(text).strip().split(":")
    return dt.time(int(h), int(m))


def now_kw(arg=None):
    if arg:
        try:
            return dt.datetime.strptime(arg, "%Y-%m-%d %H:%M")
        except ValueError:
            raise KWError('--now wants "YYYY-MM-DD HH:MM" in Kuwait time')
    return dt.datetime.now(KWT).replace(tzinfo=None, second=0, microsecond=0)


def is_trading_day(d, cfg):
    return d.weekday() in cfg["trading_days"] and d.isoformat() not in cfg["holidays"]


def market_state(now, cfg):
    d = now.date()
    if not is_trading_day(d, cfg):
        why = "a holiday in your config" if d.isoformat() in cfg["holidays"] else "Friday/Saturday weekend"
        return "closed", "%s is %s" % (d.isoformat(), why)
    t = now.time()
    if t < hm(cfg["open"]):
        return "pre-open", "opens at %s Kuwait time" % cfg["open"]
    if t < hm(cfg["continuous_close"]):
        return "open", "continuous trading until %s" % cfg["continuous_close"]
    if t < hm(cfg["close"]):
        return "closing-auction", "closing auction until %s" % cfg["close"]
    return "closed", "closed for the day at %s" % cfg["close"]


# ------------------------------------------------------------------ prices

def tick_for(price_fils, cfg):
    tick = cfg["tick_table"][0][1]
    for start, size in cfg["tick_table"]:
        if price_fils >= start:
            tick = size
    return tick


def round_tick(price_fils, cfg, mode="down"):
    tick = tick_for(price_fils, cfg)
    n = price_fils / tick
    n = math.floor(n + 1e-9) if mode == "down" else math.ceil(n - 1e-9) if mode == "up" else round(n)
    return round(n * tick, 4)


class Units:
    """Yahoo quotes Boursa Kuwait in fils ("KWF"); handle KWD quotes too."""

    def __init__(self, currency):
        self.currency = (currency or "KWF").upper()
        self.to_fils = 1000.0 if self.currency == "KWD" else 1.0

    def fils(self, p):
        return p * self.to_fils

    def kwd(self, p):
        return self.fils(p) / 1000.0


def fmt_fils(f):
    return ("%.1f" % f) if abs(f - round(f)) > 1e-6 else ("%d" % round(f))


# ------------------------------------------------------------------ data

def chart_url(sym, rng, interval, host):
    return "https://%s.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=%s" % (
        host, urllib.parse.quote(sym.upper()), rng, interval)  # keep the ".KW" suffix


def fetch(sym, rng, interval):
    last = None
    for host in HOSTS:
        for attempt in (0, 1):
            req = urllib.request.Request(chart_url(sym, rng, interval, host),
                                         headers={"User-Agent": UA, "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    return json.loads(r.read().decode("utf-8", "replace"))
            except urllib.error.HTTPError as e:
                last = e.code
                if e.code == 429 and attempt == 0:
                    time.sleep(5)
                    continue
                if e.code == 404:
                    raise KWError("Yahoo has no chart for %s (HTTP 404): Kuwaiti tickers end in .KW" % sym)
                break
            except (urllib.error.URLError, OSError) as e:
                raise KWError("could not reach Yahoo Finance: %s" % getattr(e, "reason", e))
    raise KWError("Yahoo answered HTTP %s for %s on both hosts" % (last, sym))


def read_offline(path, sym, rng, interval):
    if os.path.isdir(path):
        for ext in (".json", ".json.gz"):
            p = os.path.join(path, "%s-%s%s%s" % (sym.upper(), rng, interval, ext))
            if os.path.exists(p):
                path = p
                break
        else:
            raise KWError("no %s-%s%s.json in %s" % (sym.upper(), rng, interval, path))
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt") as f:
        return json.load(f)


def get_chart(sym, rng, interval, offline=None):
    raw = read_offline(offline, sym, rng, interval) if offline else fetch(sym, rng, interval)
    try:
        res = raw["chart"]["result"][0]
    except (KeyError, IndexError, TypeError):
        err = (raw.get("chart") or {}).get("error") if isinstance(raw, dict) else None
        raise KWError("no chart data for %s%s" % (sym, (": %s" % err.get("description")) if err else ""))
    meta = res.get("meta", {})
    q = res["indicators"]["quote"][0]
    bars = []
    for i, ts in enumerate(res.get("timestamp") or []):
        o, h, l, c, v = (q.get(k, [None])[i] for k in ("open", "high", "low", "close", "volume"))
        if None in (o, h, l, c):
            continue
        bars.append({"t": dt.datetime.fromtimestamp(ts, KWT).replace(tzinfo=None),
                     "o": float(o), "h": float(h), "l": float(l), "c": float(c), "v": float(v or 0)})
    return meta, bars


# ------------------------------------------------------------------ sessions (5-minute bars)

def sessions_5m(bars, cfg):
    """Group 5-minute bars by Kuwait date, drop off-grid ticks, find the standard slot list."""
    by_day = {}
    open_t = hm(cfg["open"])
    for b in bars:
        t = b["t"]
        if t.minute % 5 or t.second or t.time() < open_t or t.time() >= hm(cfg["close"]):
            continue
        by_day.setdefault(t.date(), {})[t.time()] = b
    if not by_day:
        return [], {}
    counts = {}
    for slots in by_day.values():
        for s in slots:
            counts[s] = counts.get(s, 0) + 1
    std = sorted(s for s, n in counts.items() if n >= 0.8 * len(by_day))
    return std, by_day


def full_sessions(std, by_day, before=None):
    out = []
    for d in sorted(by_day):
        if before and d >= before:
            continue
        if all(s in by_day[d] for s in std):
            out.append((d, [by_day[d][s] for s in std]))
    return out


def opening_range(day_bars, cfg, or_minutes):
    open_dt = dt.datetime.combine(day_bars[0]["t"].date(), hm(cfg["open"]))
    end = open_dt + dt.timedelta(minutes=or_minutes)
    rng = [b for b in day_bars if b["t"] < end]
    rest = [b for b in day_bars if b["t"] >= end]
    if not rng:
        return None
    return max(b["h"] for b in rng), min(b["l"] for b in rng), rng, rest


# ------------------------------------------------------------------ output

def write_json(name, obj, args):
    if getattr(args, "no_write", False):
        return None
    os.makedirs(OUT_DIR, exist_ok=True)
    p = os.path.join(OUT_DIR, name)
    with open(p, "w") as f:
        json.dump(obj, f, indent=2, default=str)
    return p


def read_json(name, what):
    p = os.path.join(OUT_DIR, name)
    if not os.path.exists(p):
        raise KWError("no %s yet: run %s first" % (p, what))
    with open(p) as f:
        return json.load(f)


# ------------------------------------------------------------------ status

def cmd_status(args, cfg):
    now = now_kw(args.now)
    state, why = market_state(now, cfg)
    res = {"now_kuwait": now.strftime("%Y-%m-%d %H:%M"), "weekday": now.strftime("%A"),
           "state": state, "detail": why}
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print("Boursa Kuwait, %s %s Kuwait time: %s (%s)." % (res["weekday"], res["now_kuwait"], state, why))
        if not cfg["holidays"]:
            print("Note: no holidays in %s; Eid and national holidays are not known to this tool." % CONFIG_PATH)
    return 0


# ------------------------------------------------------------------ daily scan

def rsi14(closes):
    if len(closes) < 16:
        return []
    gains, losses = [], []
    for a, b in zip(closes, closes[1:]):
        d = b - a
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag, al = sum(gains[:14]) / 14, sum(losses[:14]) / 14
    out = [100.0 if al == 0 else 100 - 100 / (1 + ag / al)]
    for g, l in zip(gains[14:], losses[14:]):
        ag, al = (ag * 13 + g) / 14, (al * 13 + l) / 14
        out.append(100.0 if al == 0 else 100 - 100 / (1 + ag / al))
    return out


def setups(closes):
    hits = []
    if len(closes) >= 21 and closes[-1] > max(closes[-21:-1]):
        hits.append("breakout_20d")
    if len(closes) >= 16:
        run_start, run_end, flag = closes[-16], closes[-6], closes[-5:]
        if run_start > 0 and run_end / run_start - 1 > 0.10 and (max(flag) - min(flag)) / max(flag) <= 0.05:
            hits.append("bull_flag")
    if len(closes) >= 21:
        ma_now, ma_prev = sum(closes[-20:]) / 20, sum(closes[-21:-1]) / 20
        if closes[-2] < ma_prev and closes[-1] > ma_now:
            hits.append("reclaim_ma20")
    r = rsi14(closes)
    if r and r[-1] < 30:
        hits.append("oversold")
    if len(r) >= 2 and r[-2] < 30 and closes[-1] > closes[-2]:
        hits.append("oversold_bounce")
    return hits, (r[-1] if r else None)


def symbols_from(args):
    syms = []
    if args.symbols:
        syms = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    elif args.watchlist:
        with open(args.watchlist) as f:
            syms = [ln.split("|")[0].strip().upper() for ln in f if ln.strip() and not ln.startswith("#")]
    if not syms:
        raise KWError("name the stocks: --symbols KFH.KW,NBK.KW or --watchlist FILE (one per line)")
    return [s if "." in s else s + ".KW" for s in syms]


def cmd_scan(args, cfg):
    syms = symbols_from(args)
    now = now_kw(args.now)
    rows, failed = [], []
    for i, s in enumerate(syms):
        if i and not args.offline:
            time.sleep(0.3)
        try:
            meta, bars = get_chart(s, "6mo", "1d", args.offline)
        except KWError as e:
            failed.append({"symbol": s, "reason": str(e)})
            continue
        u = Units(meta.get("currency"))
        # leave out today's bar while the session is still running
        bars = [b for b in bars if not (b["t"].date() == now.date() and market_state(now, cfg)[0] != "closed")]
        if len(bars) < 21:
            failed.append({"symbol": s, "reason": "only %d daily bars" % len(bars)})
            continue
        closes = [b["c"] for b in bars]
        last = bars[-1]
        value_kwd = u.kwd(last["c"]) * last["v"]
        if value_kwd < args.min_value_kwd:
            continue
        hits, r = setups(closes)
        rows.append({"symbol": s, "date": last["t"].date().isoformat(), "close_fils": round(u.fils(last["c"]), 2),
                     "close_kwd": round(u.kwd(last["c"]), 4), "volume": int(last["v"]),
                     "value_traded_kwd": round(value_kwd, 0), "rsi14": round(r, 1) if r is not None else None,
                     "chg_pct": round((closes[-1] / closes[-2] - 1) * 100, 2), "setups": hits})
    hit_rows = sorted([r for r in rows if r["setups"]], key=lambda r: -r["value_traded_kwd"])
    out = {"mode": "daily", "market": "Boursa Kuwait", "as_of": now.strftime("%Y-%m-%d %H:%M"),
           "requested": len(syms), "fetched": len(syms) - len(failed), "failed": failed, "scanned": rows, "hits": hit_rows}
    path = write_json("watchlist.json", out, args)
    if args.json:
        print(json.dumps(out, indent=2))
        return 0 if hit_rows else 1
    print("Daily scan, Boursa Kuwait, %s Kuwait time (daily closes, Yahoo, delayed)." % out["as_of"])
    print("Fetched %d of %d charts%s; %d scanned after the value-traded filter (%s KWD+)." % (
        len(syms) - len(failed), len(syms), (" (%d failed)" % len(failed)) if failed else "",
        len(rows), format(args.min_value_kwd, ",.0f")))
    for f in failed:
        print("  failed  %-10s %s" % (f["symbol"], f["reason"]))
    for r in rows:
        print("  %-10s %s  close %s fils (%.3f KWD)  %+.2f%%  RSI14 %s  value %s KWD  %s" % (
            r["symbol"], r["date"], fmt_fils(r["close_fils"]), r["close_kwd"], r["chg_pct"],
            r["rsi14"], format(r["value_traded_kwd"], ",.0f"), ", ".join(r["setups"]) or "no rule matched"))
    print("%d of %d charts matched a rule." % (len(hit_rows), len(rows)))
    if path:
        print("Wrote %s." % path)
    print("A scan lists charts that match a rule, not stocks to buy. Next: python3 kw.py entry TICKER")
    return 0 if hit_rows else 1


# ------------------------------------------------------------------ entry (opening-range breakout)

def orb_check(day_bars, cfg, or_minutes, cutoff, level=None, vol_mult=None):
    """First completed bar after the range that CLOSES above the range high (or level)."""
    r = opening_range(day_bars, cfg, or_minutes)
    if not r:
        return {"status": "no-range"}
    rh, rl, rng, rest = r
    trigger = level if level else rh
    avg_vol = sum(b["v"] for b in rng) / len(rng)
    for b in rest:
        done = b["t"] + dt.timedelta(minutes=5)
        if done > cutoff:
            break
        if b["t"].time() >= hm(cfg["no_entries_after"]):
            return {"status": "expired", "range_high": rh, "range_low": rl, "trigger": trigger}
        if b["c"] > trigger and (not vol_mult or b["v"] >= vol_mult * avg_vol):
            return {"status": "triggered", "range_high": rh, "range_low": rl, "trigger": trigger,
                    "bar_start": b["t"], "time": done, "price": b["c"]}
    last = [b for b in day_bars if b["t"] + dt.timedelta(minutes=5) <= cutoff]
    return {"status": "waiting", "range_high": rh, "range_low": rl, "trigger": trigger,
            "last": last[-1]["c"] if last else None}


def cmd_entry(args, cfg):
    sym = args.symbol.upper() if "." in args.symbol else args.symbol.upper() + ".KW"
    now = now_kw(args.now)
    day = dt.date.fromisoformat(args.date) if args.date else now.date()
    cutoff = dt.datetime.combine(day, hm(args.at)) if args.at else (
        now if day == now.date() else dt.datetime.combine(day, hm(cfg["close"])))
    if not is_trading_day(day, cfg):
        raise KWError("%s is not a Boursa Kuwait trading day (Sunday to Thursday)" % day)
    if cutoff < dt.datetime.combine(day, hm(cfg["open"])) + dt.timedelta(minutes=args.or_minutes + 5):
        raise KWError("at %s the %d-minute opening range (from %s) has no completed bar after it yet" % (
            cutoff.strftime("%H:%M"), args.or_minutes, cfg["open"]))
    meta, bars = get_chart(sym, "60d", "5m", args.offline)
    u = Units(meta.get("currency"))
    std, by_day = sessions_5m(bars, cfg)
    if day not in by_day:
        raise KWError("no 5-minute bars for %s on %s" % (sym, day))
    day_bars = [by_day[day][s] for s in sorted(by_day[day])]
    res = orb_check(day_bars, cfg, args.or_minutes, cutoff,
                    level=(args.level / u.to_fils) if args.level else None, vol_mult=args.volume_mult)
    out = {"symbol": sym, "date": day.isoformat(), "currency": u.currency, "or_minutes": args.or_minutes,
           "checked_until": cutoff.strftime("%H:%M"), **{k: (v.strftime("%H:%M") if isinstance(v, dt.datetime) else v)
                                                       for k, v in res.items()}}
    for k in ("range_high", "range_low", "trigger", "price", "last"):
        if out.get(k) is not None:
            out[k + "_fils"] = round(u.fils(out.pop(k)), 2)
    path = write_json("entry.json", out, args) if res["status"] == "triggered" else None
    if args.json:
        print(json.dumps(out, indent=2))
        return 0
    rng = "range %s to %s fils (%s-%s)" % (fmt_fils(out.get("range_low_fils", 0)), fmt_fils(out.get("range_high_fils", 0)),
                                           cfg["open"], (dt.datetime.combine(day, hm(cfg["open"])) +
                                                         dt.timedelta(minutes=args.or_minutes)).strftime("%H:%M"))
    if res["status"] == "triggered":
        print("%s %s: TRIGGERED at %s, the %s bar closed at %s fils, above %s fils. %s." % (
            sym, day, out["time"], out["bar_start"], fmt_fils(out["price_fils"]), fmt_fils(out["trigger_fils"]), rng))
        if path:
            print("Wrote %s. Next: python3 kw.py plan" % path)
    elif res["status"] == "waiting":
        gap = (out["trigger_fils"] / out["last_fils"] - 1) * 100 if out.get("last_fils") else float("nan")
        print("%s %s: waiting as of %s. Last close %s fils, %.2f%% below the trigger %s fils. %s." % (
            sym, day, out["checked_until"], fmt_fils(out.get("last_fils", 0)), gap, fmt_fils(out["trigger_fils"]), rng))
    elif res["status"] == "expired":
        print("%s %s: no breakout before %s (no new entries after that). %s." % (sym, day, cfg["no_entries_after"], rng))
    else:
        print("%s %s: no opening-range bars." % (sym, day))
    return 0


# ------------------------------------------------------------------ plan (stop and target)

def cmd_plan(args, cfg):
    e = read_json("entry.json", "kw.py entry TICKER") if not args.entry else {}
    entry = args.entry if args.entry else e["price_fils"]
    sym = args.symbol or e.get("symbol", "?")
    rh, rl = e.get("range_high_fils"), e.get("range_low_fils")
    rule = args.stop
    if rule == "mid":
        if rh is None:
            raise KWError("--stop mid needs an opening range from entry.json; use --stop-price or --stop-pct")
        stop = round_tick((rh + rl) / 2, cfg, "down")
    elif rule == "low":
        if rl is None:
            raise KWError("--stop low needs an opening range from entry.json")
        stop = round_tick(rl, cfg, "down")
    elif rule == "pct":
        stop = round_tick(entry * (1 - args.stop_pct / 100), cfg, "down")
    else:
        stop = round_tick(args.stop_price, cfg, "down")
    if stop >= entry:
        raise KWError("the stop %s fils is at or above the entry %s fils: a long trade needs the stop below" % (
            fmt_fils(stop), fmt_fils(entry)))
    risk = entry - stop
    tick = tick_for(entry, cfg)
    if risk < 2 * tick - 1e-9:
        raise KWError("the stop is only %s fils under the entry, less than two ticks (%s fils): too tight" % (
            fmt_fils(risk), fmt_fils(2 * tick)))
    target = round_tick(entry + args.target_r * risk, cfg, "nearest")
    out = {"symbol": sym, "date": e.get("date"), "entry_time": e.get("time"), "side": "buy",
           "entry_fils": entry, "stop_fils": stop, "target_fils": target, "risk_fils": round(risk, 2),
           "target_r": round((target - entry) / risk, 2), "stop_rule": rule, "or_minutes": e.get("or_minutes", cfg["or_minutes"]),
           "tick_fils": tick}
    path = write_json("plan.json", out, args)
    if args.json:
        print(json.dumps(out, indent=2))
        return 0
    print("%s plan (long): entry %s fils, stop %s fils (%s), target %s fils (%.2fR). Risk %s fils a share, tick %s fils." % (
        sym, fmt_fils(entry), fmt_fils(stop), rule, fmt_fils(target), out["target_r"], fmt_fils(risk), fmt_fils(tick)))
    if path:
        print("Wrote %s. Next: python3 kw.py timemachine, then python3 kw.py size" % path)
    return 0


# ------------------------------------------------------------------ time machine

def cmd_timemachine(args, cfg):
    p = read_json("plan.json", "kw.py plan")
    sym, day = p["symbol"], dt.date.fromisoformat(p["date"])
    meta, bars = get_chart(sym, "60d", "5m", args.offline)
    u = Units(meta.get("currency"))
    std, by_day = sessions_5m(bars, cfg)
    past = full_sessions(std, by_day, before=day)
    if len(past) < 20:
        raise KWError("only %d full past sessions in the data; the replays need at least 20" % len(past))
    n_slots = len(std)
    entry, stop, target = (p[k] / u.to_fils for k in ("entry_fils", "stop_fils", "target_fils"))
    risk = entry - stop
    tr = (target - entry) / risk
    et = hm(p["entry_time"]) if p.get("entry_time") else None
    # entry happens at the close of the bar that ENDS at entry_time
    idx = next((i for i, s in enumerate(std)
                if et and (dt.datetime.combine(day, s) + dt.timedelta(minutes=5)).time() == et), None)
    if idx is None:
        raise KWError("the entry time %s is not the end of a standard 5-minute bar" % p.get("entry_time"))
    pool = [[] for _ in range(n_slots)]
    for _, bs in past:
        for k in range(1, n_slots):
            pc = bs[k - 1]["c"]
            pool[k].append((bs[k]["o"] / pc, bs[k]["h"] / pc, bs[k]["l"] / pc, bs[k]["c"] / pc))
    rnd = random.Random(args.seed)
    w = args.window
    outcomes = {"target": 0, "stop": 0, "neither": 0}
    rs, finals = [], []
    for _ in range(args.replays):
        price, res = entry, None
        for i in range(idx + 1, n_slots):
            j = min(max(i + rnd.randint(-w, w), 1), n_slots - 1)
            o, h, l, c = rnd.choice(pool[j])
            if price * l <= stop:
                res = "stop"
                break
            if price * h >= target:
                res = "target"
                break
            price *= c
        if res == "stop":
            rs.append(-1.0)
        elif res == "target":
            rs.append(tr)
        else:
            res = "neither"
            rs.append((price - entry) / risk)
        outcomes[res] += 1
        finals.append(price if res == "neither" else (stop if res == "stop" else target))
    # history: the same ORB rule on every past full session
    hist = {"target": 0, "stop": 0, "neither": 0, "no_trigger": 0}
    for d, bs in past:
        r = orb_check(bs, cfg, p.get("or_minutes", cfg["or_minutes"]), dt.datetime.combine(d, hm(cfg["close"])))
        if r["status"] != "triggered":
            hist["no_trigger"] += 1
            continue
        e0 = r["price"]
        s0 = (r["range_high"] + r["range_low"]) / 2 if p["stop_rule"] == "mid" else r["range_low"]
        if p["stop_rule"] not in ("mid", "low"):
            s0 = e0 * (stop / entry)
        if s0 >= e0:
            hist["no_trigger"] += 1
            continue
        t0 = e0 + tr * (e0 - s0)
        outcome = "neither"
        for b in [b for b in bs if b["t"] > r["bar_start"]]:
            if b["l"] <= s0:
                outcome = "stop"
                break
            if b["h"] >= t0:
                outcome = "target"
                break
        hist[outcome] += 1
    n = args.replays
    decided = outcomes["target"] + outcomes["stop"]
    share = outcomes["target"] / decided if decided else 0.0
    breakeven = 1 / (1 + tr)
    gap = (share - breakeven) * 100
    lean = "Close to break-even" if abs(gap) < 5 else (
        ("Leans toward the target" if gap > 0 else "Leans toward the stop") if abs(gap) < 15 else
        ("Strongly toward the target" if gap > 0 else "Strongly toward the stop"))
    fs = sorted(finals)
    pct = lambda q: fs[min(int(q * len(fs)), len(fs) - 1)]
    out = {"symbol": sym, "date": p["date"], "replays": n, "seed": args.seed, "past_sessions": len(past),
           "bars_per_session": n_slots, "outcomes": outcomes,
           "target_share_of_decided": round(share, 4), "breakeven_share": round(breakeven, 4),
           "avg_r": round(sum(rs) / n, 3), "verdict": lean,
           "exit_price_fils_p5_p50_p95": [round(u.fils(pct(q)), 1) for q in (0.05, 0.5, 0.95)],
           "history": hist}
    path = write_json("timemachine.json", out, args)
    if args.json:
        print(json.dumps(out, indent=2))
        return 0
    print("Time Machine, %s %s: %s replays (seed %d) from %d past full sessions of %d five-minute bars." % (
        sym, p["date"], format(n, ","), args.seed, len(past), n_slots))
    print("  target first %5.1f%%   stop first %5.1f%%   neither by %s %5.1f%%" % (
        100 * outcomes["target"] / n, 100 * outcomes["stop"] / n, cfg["close"], 100 * outcomes["neither"] / n))
    print("  target share of decided %.1f%% vs break-even %.1f%% at %.2fR; average R %+.2f" % (
        100 * share, 100 * breakeven, tr, out["avg_r"]))
    print("  exit price (fils: stop, target or the %s price) 5th / median / 95th: %s / %s / %s" % ((cfg["close"],) + tuple(fmt_fils(x) for x in out["exit_price_fils_p5_p50_p95"])))
    trig = len(past) - hist["no_trigger"]
    print("  history: the rule fired on %d of %d past sessions -> target %d, stop %d, neither %d" % (
        trig, len(past), hist["target"], hist["stop"], hist["neither"]))
    print("Verdict: %s." % lean)
    if outcomes["neither"] / n > 0.4:
        print("Note: over 40%% of replays hit neither side before %s; the closing auction decides those." % cfg["close"])
    print("A simulation from the stock's own recent bars is not a prediction. Next: python3 kw.py size")
    if path:
        print("Wrote %s." % path)
    return 0


# ------------------------------------------------------------------ size

def cmd_size(args, cfg):
    p = read_json("plan.json", "kw.py plan")
    cap = args.capital if args.capital is not None else cfg["capital_kwd"]
    maxloss = args.max_loss if args.max_loss is not None else cfg["max_loss_kwd"]
    entry_kwd, stop_kwd = p["entry_fils"] / 1000, p["stop_fils"] / 1000
    risk_kwd = entry_kwd - stop_kwd
    fee = cfg["fee_pct"] / 100
    per_share_loss = risk_kwd + fee * (entry_kwd + stop_kwd)
    limits = {
        "max loss per trade": math.floor(maxloss / per_share_loss + 1e-9),
        "position cap (%.0f%% of capital)" % cfg["position_cap_pct"]: math.floor(cap * cfg["position_cap_pct"] / 100 / entry_kwd + 1e-9),
        "cash after %.0f%% buffer" % cfg["cash_buffer_pct"]: math.floor(cap * (1 - cfg["cash_buffer_pct"] / 100) / entry_kwd + 1e-9),
    }
    lot = max(int(cfg["lot"]), 1)
    decider = min(limits, key=limits.get)
    shares = (limits[decider] // lot) * lot
    if shares <= 0:
        raise KWError("no whole %s fits: the stop is %.3f KWD a share away and the max loss is %.3f KWD" % (
            "lot" if lot > 1 else "share", risk_kwd, maxloss))
    order = {"symbol": p["symbol"], "side": "buy", "type": "limit", "qty": shares,
             "limit_price_fils": p["entry_fils"], "stop_loss_fils": p["stop_fils"], "take_profit_fils": p["target_fils"],
             "value_kwd": round(shares * entry_kwd, 3), "max_loss_at_stop_kwd": round(shares * per_share_loss, 3),
             "decided_by": decider, "placed": False}
    path = write_json("orders.json", [order], args)
    if args.json:
        print(json.dumps(order, indent=2))
        return 0
    print("%s: %s shares at %s fils = %s KWD. Max loss at the stop %.3f KWD (limit %.3f). Decided by: %s." % (
        p["symbol"], format(shares, ","), fmt_fils(p["entry_fils"]), format(order["value_kwd"], ",.3f"),
        order["max_loss_at_stop_kwd"], maxloss, decider))
    for k, v in limits.items():
        print("  %-32s %s shares" % (k, format(v, ",")))
    print("Nothing was placed. Enter it with your Boursa Kuwait broker yourself (stop and target as separate orders).")
    if path:
        print("Wrote %s." % path)
    return 0


# ------------------------------------------------------------------ shariah screen

def cmd_shariah(args, cfg):
    """AAOIFI Shari'ah Standard No. 21 style financial-ratio screen (market-cap denominators)."""
    checks = []
    if args.debt is not None:
        checks.append(("interest-bearing debt / market cap", args.debt / args.mcap, 0.30))
    if args.deposits is not None:
        checks.append(("interest-bearing deposits & securities / market cap", args.deposits / args.mcap, 0.30))
    if args.nonpermissible_income is not None:
        if not args.revenue:
            raise KWError("--nonpermissible-income needs --revenue")
        checks.append(("non-permissible income / total revenue", args.nonpermissible_income / args.revenue, 0.05))
    if not checks:
        raise KWError("give at least one of --debt, --deposits, --nonpermissible-income (with --mcap / --revenue)")
    rows = [{"ratio": n, "value_pct": round(v * 100, 2), "limit_pct": lim * 100, "pass": v <= lim} for n, v, lim in checks]
    ok = all(r["pass"] for r in rows) and args.activity != "no"
    out = {"symbol": args.symbol, "activity_screen": args.activity, "ratios": rows,
           "result": "PASS" if ok else "FAIL", "standard": "AAOIFI Shari'ah Standard No. 21 thresholds"}
    if args.dividend is not None and args.nonpermissible_income is not None:
        out["purification_per_share"] = round(args.dividend * args.nonpermissible_income / args.revenue, 6)
    if args.json:
        print(json.dumps(out, indent=2))
        return 0 if ok else 1
    print("Shariah screen%s (AAOIFI Standard No. 21 thresholds):" % ((" for " + args.symbol) if args.symbol else ""))
    print("  business activity: %s" % {"yes": "compliant (stated)", "no": "NOT compliant (stated)",
                                       "unknown": "not checked: confirm the core business is permissible"}[args.activity])
    for r in rows:
        print("  %-52s %6.2f%%  limit %4.0f%%  %s" % (r["ratio"], r["value_pct"], r["limit_pct"], "pass" if r["pass"] else "FAIL"))
    if "purification_per_share" in out:
        print("  dividend purification: %.6f per share (dividend x non-permissible income share)" % out["purification_per_share"])
    print("Result: %s. A ratio screen, not a fatwa: the issuer's Shariah board and your own scholar decide." % out["result"])
    return 0 if ok else 1


# ------------------------------------------------------------------ main

def main(argv=None):
    ap = argparse.ArgumentParser(description="Boursa Kuwait day-trading tool (kw.py)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--offline")
        p.add_argument("--now")
        p.add_argument("--no-write", action="store_true")
        p.add_argument("--json", action="store_true")
        return p

    common(sub.add_parser("status"))
    s = common(sub.add_parser("scan"))
    s.add_argument("--symbols")
    s.add_argument("--watchlist")
    s.add_argument("--min-value-kwd", type=float, default=0.0)
    e = common(sub.add_parser("entry"))
    e.add_argument("symbol")
    e.add_argument("--date")
    e.add_argument("--at")
    e.add_argument("--or-minutes", type=int, default=None)
    e.add_argument("--level", type=float, help="trigger level in fils instead of the range high")
    e.add_argument("--volume-mult", type=float)
    pl = common(sub.add_parser("plan"))
    pl.add_argument("--stop", choices=["mid", "low", "pct", "price"], default="mid")
    pl.add_argument("--stop-pct", type=float, default=1.0)
    pl.add_argument("--stop-price", type=float, help="fils")
    pl.add_argument("--target-r", type=float, default=2.0)
    pl.add_argument("--entry", type=float, help="fils, instead of entry.json")
    pl.add_argument("--symbol")
    t = common(sub.add_parser("timemachine"))
    t.add_argument("--replays", type=int, default=10000)
    t.add_argument("--seed", type=int, default=19)
    t.add_argument("--window", type=int, default=2)
    z = common(sub.add_parser("size"))
    z.add_argument("--capital", type=float, help="KWD")
    z.add_argument("--max-loss", type=float, help="KWD per trade")
    sh = common(sub.add_parser("shariah"))
    sh.add_argument("--symbol")
    sh.add_argument("--mcap", type=float)
    sh.add_argument("--debt", type=float)
    sh.add_argument("--deposits", type=float)
    sh.add_argument("--nonpermissible-income", type=float)
    sh.add_argument("--revenue", type=float)
    sh.add_argument("--dividend", type=float)
    sh.add_argument("--activity", choices=["yes", "no", "unknown"], default="unknown")

    args = ap.parse_args(argv)
    try:
        cfg = load_config()
        if args.cmd == "entry" and args.or_minutes is None:
            args.or_minutes = cfg["or_minutes"]
        if args.cmd == "plan" and args.stop == "price" and args.stop_price is None:
            raise KWError("--stop price needs --stop-price FILS")
        if args.cmd == "shariah" and (args.debt is not None or args.deposits is not None) and not args.mcap:
            raise KWError("--debt and --deposits need --mcap (same currency)")
        return {"status": cmd_status, "scan": cmd_scan, "entry": cmd_entry, "plan": cmd_plan,
                "timemachine": cmd_timemachine, "size": cmd_size, "shariah": cmd_shariah}[args.cmd](args, cfg)
    except KWError as e:
        print(str(e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
