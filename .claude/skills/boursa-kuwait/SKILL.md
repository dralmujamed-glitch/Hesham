---
name: boursa-kuwait
description: >-
  Boursa Kuwait day-trading desk. The Kuwait-market version of the trader-*
  pack: Kuwait time (UTC+3), the Sunday-Thursday week, the 09:00-12:30
  continuous session plus the closing auction to 12:40, prices in fils and
  money in KWD, Boursa tick sizes, and ".KW" Yahoo tickers kept intact. One
  tool, kw.py, runs the whole chain: market status, a daily-close scan
  (20-day breakout, bull flag, reclaim of the 20-day average, oversold,
  oversold bounce), an opening-range breakout entry, a stop and target
  plan, a 10,000-replay Time Machine built from the stock's own Kuwait
  sessions, position sizing in KWD, and an AAOIFI-style Shariah ratio
  screen with dividend purification. Never places an order. Use when the
  user names a Kuwaiti stock (KFH, NBK, ZAIN, AGILITY, BOUBYAN, WARBA, GBK,
  KIB, ...), a ".KW" ticker, Boursa Kuwait, the Kuwait market, or asks for
  a Shariah screen.
argument-hint: "[status | scan | entry TICKER | plan | timemachine | size | shariah]"
---

# boursa-kuwait

Adapted from the trader-* skills (Jakeschincariol/day-trader-skill, MIT).
Those tools assume New York hours, US dollars and cents, and rewrite
`KFH.KW` to `KFH-KW`, so they cannot be used on Boursa Kuwait. Use this skill
instead for any Kuwaiti stock.

`${CLAUDE_SKILL_DIR}` is this skill's folder. Run from the project root; files
go to `trader/kw/`.

```bash
python3 "${CLAUDE_SKILL_DIR}/kw.py" status                                # open / closing-auction / closed
python3 "${CLAUDE_SKILL_DIR}/kw.py" scan --symbols KFH,NBK,ZAIN,BOUBYAN   # ".KW" is added when missing
python3 "${CLAUDE_SKILL_DIR}/kw.py" entry KFH.KW                          # opening-range breakout, today
python3 "${CLAUDE_SKILL_DIR}/kw.py" entry KFH.KW --date 2026-11-05 --at 10:30
python3 "${CLAUDE_SKILL_DIR}/kw.py" plan --stop mid --target-r 2          # or --stop low | pct --stop-pct 1 | price --stop-price 750
python3 "${CLAUDE_SKILL_DIR}/kw.py" timemachine                           # 10,000 replays + every past session
python3 "${CLAUDE_SKILL_DIR}/kw.py" size --capital 10000 --max-loss 50    # KWD
python3 "${CLAUDE_SKILL_DIR}/kw.py" shariah --symbol KFH.KW --activity yes \
    --mcap 9000 --debt 900 --deposits 400 --nonpermissible-income 3 --revenue 1200 --dividend 0.02
```

Flags on every command: `--offline PATH` (a saved Yahoo chart, or a folder of
`<TICKER>-60d5m.json` / `<TICKER>-6mo1d.json`), `--now "YYYY-MM-DD HH:MM"`
(Kuwait time), `--no-write`, `--json`. Tests (offline, synthetic data):
`python3 "${CLAUDE_SKILL_DIR}/tests/test_kw.py"`.

## Files

| file | written by | read by |
| --- | --- | --- |
| `trader/kw/config.json` | you (copy `config.example.json`) | every command |
| `trader/kw/watchlist.json` | `scan` | you |
| `trader/kw/entry.json` | `entry` (only when triggered) | `plan` |
| `trader/kw/plan.json` | `plan` | `timemachine`, `size` |
| `trader/kw/timemachine.json` | `timemachine` | you |
| `trader/kw/orders.json` | `size` (`"placed": false`) | you, to key in at your broker |

## Market rules it uses (defaults, editable in config)

| item | default | note |
| --- | --- | --- |
| week | Sunday to Thursday | Friday and Saturday closed |
| session | 09:00 open, continuous to 12:30, closing auction to 12:40 | verify on boursakuwait.com.kw |
| holidays | none | add Eid, National/Liberation Day etc. to `holidays`; Islamic dates follow moon sighting |
| prices | fils (Yahoo currency `KWF`); 1 KWD = 1,000 fils | a `KWD` quote is converted |
| tick | 0.1 fils below 100 fils, 1 fils from 100 fils | `tick_table`; check the current Boursa rulebook |
| opening range | first 15 minutes (09:00-09:15) | `or_minutes` |
| no new entries after | 12:15 | `no_entries_after` |

The Time Machine does not assume a bar count: it learns the standard session
from the data (5-minute slots present on at least 80 % of days) and uses only
full sessions before the plan's date, needing at least 20.

## Steps

1. `status`. If closed, say so and when it opens.
2. `scan` on the user's names. Report fetched / scanned / matched, the date of
   the closes, and each match with its rule. Say "matched a rule", never "a buy".
3. The user picks a chart. `entry TICKER`: say waiting (and how far), triggered
   (time and price in fils), or expired.
4. `plan`: entry, stop, target in fils, R and the tick size. Refusals are
   plain: stop at or above entry, or less than two ticks away.
5. `timemachine`: target-first / stop-first / neither, the target share against
   the break-even share, average R, the history count, and the verdict line.
6. `size`: shares, value and max loss in KWD, and which limit decided.
7. For a Shariah-conscious investor, `shariah` with figures from the latest
   financial statements (same currency throughout). KFH, Boubyan, Warba and
   KIB are Islamic banks; still run the ratios, and say the result is a ratio
   screen, not a fatwa.

## Rules

- Prices in fils with KWD alongside; money in KWD. Never in dollars.
- Say the data is Yahoo, delayed and unofficial, and give its time.
- Never print a profit figure, never pick the stock, never call a match a buy.
- Nothing is placed. Boursa Kuwait orders are entered by the user at their
  own broker; `trader-broker` (Alpaca, US only) cannot trade Kuwaiti stocks.
- Education and tooling, not financial advice.

## Shariah screen

Thresholds follow AAOIFI Shari'ah Standard No. 21: interest-bearing debt and
interest-bearing deposits/securities each at most 30 % of market
capitalisation, non-permissible income at most 5 % of total revenue, plus a
qualitative business-activity screen (`--activity yes|no|unknown`).
Purification per share = dividend x (non-permissible income / revenue). Other
methodologies (S&P, MSCI, DJIM) use total assets or 36-month average market
cap as the denominator and can disagree near the limits; say which one was used.
