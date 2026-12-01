# Pre-market Gap Scanner

Scans every US-listed common stock (NASDAQ, NYSE, NYSE American) before the open and keeps those with:

| Filter | Default | Flag |
|---|---|---|
| Gap up vs. previous close | > 5% | `--min-gap` |
| Latest pre-market price | > $3 | `--min-price` |
| Pre-market volume (04:00 ET → now) | > 50,000 shares | `--min-volume` |

**Data:** prices, gap % and pre-market volume come from Yahoo Finance 1-minute bars (via `yfinance`). The one-sentence catalyst comes from Benzinga — through the Benzinga News API when `BENZINGA_API_KEY` is set, otherwise from Benzinga stories in Yahoo's ticker news feed (falling back to the latest headline from any source).

## Quick start

```bash
pip install -r requirements.txt
python premarket_scanner.py                        # full scan (~7,000 symbols, a few minutes)
python premarket_scanner.py --tickers APLD,PLTR    # quick scan of specific tickers
```

Example output:

```
Ticker       Price    Gap %   Catalyst
-----------------------------------------------------------------------
BIG         $26.00  +30.00%   Shares jump after FDA approval of lead drug.
GOOD        $11.00  +10.00%   Company beats Q3 estimates and raises guidance.
```

Each run writes `scans/premarket_scan_YYYY-MM-DD.json`:

```json
{
  "scan_date": "2026-10-09",
  "generated_at_et": "2026-10-09 09:00:12 EDT",
  "criteria": {"min_gap_pct": 5.0, "min_price": 3.0, "min_premarket_volume": 50000},
  "symbols_scanned": 6912,
  "count": 2,
  "results": [
    {"ticker": "BIG", "price": 26.0, "gap_pct": 30.0,
     "catalyst": "Shares jump after FDA approval of lead drug.",
     "prev_close": 20.0, "premarket_volume": 160000,
     "catalyst_source": "Benzinga", "catalyst_headline": "...", "catalyst_url": "..."}
  ]
}
```

When it re-runs after the 09:30 open, **Price / Gap %** use the latest trade (vs. yesterday's close) and the volume filter stays on **pre-market** volume. Each run overwrites that day's file with the latest list.

---

# Automation + Telegram (`run_cycle.py`)

## Schedule (New York time, US trading days; NYSE holidays skipped)

NYSE early-close days (13:00 ET — day after Thanksgiving, Christmas Eve; `NYSE_EARLY_CLOSE` in `run_cycle.py`):
Scanner A stops at 12:00 and Scanner B at 12:35, and the EOD summary can run any time after 13:00.
portfolio_stage uses the same calendar.

| | Runs | Bangkok time (until 1 Nov) | Bangkok time (after 1 Nov) |
|---|---|---|---|
| Scanner A — pre-market gappers | 08:30, 09:00 … 14:00 (every 30 min, 12 runs) | 19:30 → 01:00 | 20:30 → 02:00 |
| Scanner B — Trend-join Long | 08:35, 09:05 … 14:35 (5 min after each A, last before 15:00, 13 runs) | 19:35 → 01:35 | 20:35 → 02:35 |

After **every Scanner B run** your bot gets one message:

```
[Scanner A: Pre-market Gappers]
🕒 Scan 10:00 ET · 2026-10-09
Filters: gap >5% · price >$3 · PM vol >50K

1. APLD $31.25 +8.20% · PM vol 1.2M
   📰 Applied Digital beat Q1 estimates.
2. …

[Scanner B: Trend-join Long Hits]
🕒 Scan 10:05 ET · 1 valid entry / 6 tickers

✅ APLD — LONG entry $31.25 @ 10:07 ET
   Y-High $30.90 · PM-High $31.10 · HOD $31.18 · SMA200 $21.70
   Last $31.40 · Gap +8.20%
   📰 Applied Digital beat Q1 estimates.

Watching: LEVI (< PM-High); BULL (< SMA200)
```
Before 10:00 ET Scanner B shows the candidates as "waiting 10:00". Long lists are split across messages automatically.

## 1. Create the Telegram bot (2 minutes)
1. In Telegram, open **@BotFather** → `/newbot` → follow the prompts → copy the **token** (`123456:ABC…`).
2. Open your new bot and send it any message (e.g. `hi`).
3. Visit `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser → find `"chat":{"id": 123456789 …}` → that number is your **chat id**. (For a group, add the bot to the group, post a message, and use the negative id.)
4. Test:
   ```bash
   export TELEGRAM_BOT_TOKEN=123456:ABC...   # Windows: set TELEGRAM_BOT_TOKEN=...
   export TELEGRAM_CHAT_ID=123456789
   python telegram_notify.py --test
   ```

## 2. Run it — pick one

**Option A — always-on computer or VPS (exact timing, recommended)**
```bash
python run_cycle.py --loop
```
It sleeps until each slot, handles US daylight saving and holidays by itself. Keep it running with `tmux`/`screen`, a systemd service, or Windows Task Scheduler "at log on".

**Option B — GitHub Actions (no computer needed)**
1. Push this folder to a GitHub repo.
2. Settings → Secrets and variables → Actions → add `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (and optionally `BENZINGA_API_KEY`, and `FRED_API_KEY` — a free key from fred.stlouisfed.org used for credit spreads and the 2Y yield; also put `FRED_API_KEY=...` in `.env` on the PC).
3. `.github/workflows/scanners.yml` fires every 30 min and runs the matching slot; results are committed to `scans/`, `signals/`, `watchlists/`. Use **Actions → Scanners → Telegram → Run workflow** (optionally with slot `10:00`) to test.
   * GitHub can start scheduled jobs a few minutes late; Scanner B then runs right after Scanner A.
   * ~13 runs/day uses roughly 2,000+ Actions minutes/month — free for **public** repos; a private repo may exceed the free 2,000 minutes.

## Useful commands
```bash
python run_cycle.py --show-schedule          # today's slots in ET and Bangkok time
python run_cycle.py --slot 10:00 --dry-run   # run one cycle now, print the message instead of sending
python run_cycle.py --slot 10:00 --tickers APLD,PLTR   # quick cycle on a few tickers
```

---

# Trend-join Long — Strategy Scanner

Filters the pre-market gappers above and flags a **VALID ENTRY** when, **after 10:00 AM ET**, all of these pass on a 1-minute bar:

1. Price > yesterday's daily high
2. Yesterday's close > daily 200 SMA
3. Price > today's pre-market high (04:00–09:30 ET)
4. Price > current high of day — the bar closes at a new regular-session high

The first bar that passes all four is the signal (time + entry price are recorded).

## Two ways to run it (same logic in both)

### 1. TradingView — `tradingview/trend_join_long.pine`
1. **Import the day's gappers:** Watchlist panel → `⋯` → *Import list…* → pick `watchlists/tradingview_YYYY-MM-DD.txt` (written automatically after the pre-market scan; or run `python strategy_scanner.py --watchlist-only`).
2. **Add the script:** Pine Editor → paste the file → *Save* → *Add to chart*. Use a **1–5 min chart with extended hours ON** (needed for the pre-market high). Add it to *Favorites*.
3. **Scan the whole list at once:** Products → *Pine Screener* → choose the watchlist and the *Trend-join Long Scanner* indicator → timeframe 1m → filter `Signal fired today = 1`.
4. **Automated alerts:** on a chart, *Create alert* → condition *Trend-join Long Scanner* → **Any alert() function call** → enable *Webhook URL* if you want the JSON pushed to a server. Payload:
   ```json
   {"strategy":"Trend-join Long","signal":"VALID_ENTRY","ticker":"APLD","exchange":"NASDAQ",
    "price":31.25,"time_et":"2026-10-09T10:07:00","yesterday_high":30.9,"yesterday_close":30.4,
    "sma200":21.7,"premarket_high":31.1,"hod_before_signal":31.18}
   ```
   (TradingView alerts are per-symbol; one alert per ticker, or use the Pine Screener for the list. Webhooks need a paid TradingView plan.)

The chart also shows the three levels, a green **TJL** marker on the signal bar, and a ✅/❌ checklist table.

### 2. Python, fully automated — `strategy_scanner.py`
```bash
python strategy_scanner.py            # reads the latest scans/premarket_scan_*.json, must be 10:00–16:00 ET
python strategy_scanner.py --force    # run at any time (testing)
```
Writes, for automated reporting:
* `signals/trend_join_long_YYYY-MM-DD.json` — valid entries + every candidate's per-criterion result
* `signals/trend_join_long_YYYY-MM-DD.md` — ready-to-post summary table
* if `WEBHOOK_URL` is set → POSTs `{"text": <report>, "content": <report>, "report": <json>}` (works with Slack and Discord incoming webhooks)

Statuses: `VALID_ENTRY`, `NO_SIGNAL` (with which criteria fail now), `FAIL` (below 200 SMA), `WAITING` (before 10:00), `NO_DATA`.

### Schedule
Scheduled automatically by `run_cycle.py` (see *Automation + Telegram* above): every 30 min from 08:35 to 14:35 ET, each run re-checking the whole day so far, so signals that trigger at any time after 10:00 are caught.

## Notes
* Benzinga News API keys come from benzinga.com/apis (paid; a trial is available). Without one, the script still pulls Benzinga stories where Yahoo carries them.
* Yahoo data via `yfinance` is unofficial and for personal use; it can occasionally rate-limit — failed batches are skipped and the scan continues.
* Not investment advice.

---

# Trade plan in 🚨 alerts + daily journal

Every 🚨 alert now includes a mechanical trade plan (settings in **`trade_config.json`** — edit on GitHub, no code change needed):

| Setting | Default | Meaning |
|---|---|---|
| `risk_per_trade_usd` | 100 | Max $ lost if the stop is hit → sets the share count |
| `max_position_usd` | 10000 | Position size cap (shares × entry) |
| `stop_atr_buffer` | 0.25 | Stop = breakout level − 0.25 × daily ATR(14) |
| `min_stop_pct` | 0.5 | Stop is at least 0.5 % below entry |
| `wide_stop_pct` | 8 | Stops wider than this get a ⚠️ warning |
| `targets_r` | [1, 2] | Targets shown in the alert (entry + n × risk) |
| `exit_target_r` | 2 | Target used when scoring trades in the journal |

Breakout level = highest of yesterday's high, pre-market high and the high of day before the signal.

**Daily summary (16:20 ET, silent):** `.github/workflows/eod.yml`, triggered by a 3rd cron-job.org job.
It replays each alert's frozen plan on 1-minute bars (stop → −1R, target → +2R, else exit at the close;
stop assumed first if both hit in the same minute), appends the result to **`history/trades.csv`**
(open in Excel) and sends today's results plus all-time win rate, average R, total R, profit factor
and max drawdown. Back-test of the rules only — no slippage or commissions. Not investment advice.

Score a past day manually: Actions → *Daily summary (EOD)* → Run workflow → date `YYYY-MM-DD`
(only days that have alerts in `history/signals/`).

---

## 🧪 Swing test (shadow plan, `swing_journal.py`)
Each 🚨 alert is also replayed with a swing plan, side by side on the same alerts, before anything changes. The EOD
job replays the signal day on 1-minute bars, then every later day on daily bars (gap below the stop = filled at the
open), keeps one row per alert and variant in **`history/swing_trades.csv`**, and adds a "🧪" block to the summary
(win rate / avg R / total R next to the intraday plan on the same alerts). Alerts since `swing.start_date` are
back-filled automatically (Yahoo keeps 1-minute bars ~30 days). Rows store a rule id, so letters can change.

**Current test — C `half2r` (since 2026-12-01):** the alert's own stop and size (identical to the intraday plan);
no 2R on the signal day → everything out at the close (same as the intraday plan); at 2R sell half and move the
stop to the entry; the other half runs until the first daily close below EMA9 (time limit 20 trading days).
So C = the intraday plan until 2R, then half of the winner keeps running (never worse than +1R once 2R is hit).

**Retired** (rows kept, no longer updated): `orig` (2026-11-02); `be3r` (A: 5-min-low stop, 1/3 at 3R and 5R,
stop to entry after 3R) and `be3r_d1` (B: A + out at the day-1 close without 3R) on 2026-12-01 — over 89 alerts
(26 Oct–27 Nov) the intraday plan made +30R (51 % wins, worst drawdown −5R) vs A +7.9R and B +8.2R incl. open trades
(35 % / 44 % wins, drawdowns −25.6R / −16.2R); the tight 5-min-low stop was hit far more often.
Settings: `"swing"` in `trade_config.json` — per variant `stop_from` ("plan"), `partials`, `be_after`,
`day1_exit_unless`.

## 🌐 Sector rotation page (GitHub Pages)
`docs/index.html` is a static page that reads `docs/data/sectors.json`, rebuilt after every US close by
`.github/workflows/sector-site.yml` (`python tools/build_sector_site.py`). Universe: the 11 SPDR sectors + SMH vs SPY
(market data only). Views: relative rotation (RS-ratio / RS-momentum on daily closes, 5-week or 3-month trails,
a point every 1 or 5 days), 3-month vs 1-month return minus SPY, a Weinstein-stage cycle, and a sortable table.
One-time setup: **Settings › Pages › Build and deployment › Deploy from a branch › `main` / `/docs`**, then run the
"Sector rotation page" workflow once. The site is public (the repo is public), so nothing from the portfolio goes there.

## 🏛 US Treasury yields (`portfolio_stage/rates.py`)
3M / 5Y / 10Y / 30Y from Yahoo (^IRX ^FVX ^TNX ^TYX) and 2Y from treasury.gov (CSV, then XML feed), FRED DGS2 or Yahoo 2YY=F, whichever answers first. The morning message
gets a short block (levels, 5-day change in bp, 10Y−2Y) and alerts — only when new since the previous run — for a
fast 10Y rise (≥20bp in 5 days / ≥40bp in a month), 10Y crossing 5.25 % / 5.5 %, a 52-week high in 10Y or 30Y, and the
10Y−2Y curve inverting or turning positive. The web page shows a year of each tenor and the curve today vs 1 month
and 1 year ago. Thresholds: `rates` in `config.yaml`.

## 💳 Corporate credit spreads (`portfolio_stage/credit.py`)
Is the bond market pricing risk before the stock market? Option-adjusted spreads from FRED (ICE BofA, a day behind):
HY (`BAMLH0A0HYM2`), BB, B, CCC and BBB, plus the AAA effective yield for reference only (it moves with Treasury yields
and the Fed, not with credit risk — which is why the popular "S&P 500 vs AAA yield" chart is not used as a signal).
Status, worst wins: **ปกติ** · **ตึงตัว** (HY ≥+50bp in a month or ≥+100bp off its 1-year low, or CCC−BB ≥+150bp in a
month = stress in the weakest names) · **เตือน** (BB or BBB widening too = reaching good companies, or HY ≥500bp) ·
**วิกฤต** (HY ≥700bp). Divergence flag: SPY within 5 % of its 52-week high while HY is ≥75bp off its low. The morning
message gets a short block; alerts fire only on a status change, the divergence flag turning on/off, or BBB at a
1-year wide. The web page shows HY (inverted axis) against SPY and the four rating buckets on a log scale.
Thresholds: `credit` in `config.yaml`. FRED may only carry a few years of ICE history, so only bp changes and
1-year ranges are used.

## Size filter (mid & large caps only)
Scanner A keeps only stocks with a **market cap ≥ $2B** (Yahoo quote `marketCap`; unknown caps such as ETFs are
dropped) and lowers the gap threshold to **3 %**, because big stocks rarely gap 5 %. The funnel in the 30-min
report shows the step; dropped small caps are listed in the run log. ข้อ A uses the same $2B floor
(`"pullback": {"min_market_cap": ...}`). Change with `--min-gap / --min-mcap` or env `SCANNER_MIN_GAP`,
`SCANNER_MIN_MCAP` (0 = off).

## 🧾 Options shadow test (`options_shadow.py`)
Nothing is traded. After every new 🚨/🎯 alert the bot picks one call (first expiry ≥ 7 days, highest strike at or
below the entry) and saves its bid/ask/IV/open interest (`history/options_signals/`). The EOD run scores it two
ways — a Black-Scholes estimate at the stock plan's exit (entry IV, sold at mid − half spread) and the contract's
real bid after the close — as % of the premium paid at the ask, i.e. in R if the premium is 1R
(`history/options_trades.csv`, "🧾 ออปชันเงา" block in the EOD message). Settings: `"options"` in `trade_config.json`.

## 🏦 Long-term label in intraday alerts (`INVEST_GATE`)

Every 🚨/🎯 alert is a **trade** (⚡ เล่นรอบ: stop, sell at the target or the close). Each stock in the alert also gets
one 🏦 line saying whether it is a **long-term add** for the Dime portfolio:
`✅ เติมได้` (weekly add gate passed — tier, Stage, reason, daily setup), `⛔ ยังไม่ให้เติม` (reason) or
`ไม่ได้ถืออยู่`, plus `📅 งบออก …` when earnings are within 7 days and `⚠️ เก่า N วัน` if the list is older than 4 days.

How it stays private: the home PC run (`portfolio_stage run`, 05:30) sends the gate of every holding to the
repository **secret** `INVEST_GATE` with the GitHub CLI (`gh secret set`, value on stdin). Secrets cannot be read
from outside and are masked in logs; the 🏦 line exists only in the Telegram message, never in `history/` or `signals/`.
Setup once on the PC: install GitHub CLI, run `gh auth login`, keep `gate_export: enabled: true` in `config.yaml`.
The morning Telegram ends with `🏦 ป้ายลงทุนยาวส่งขึ้น GitHub แล้ว …` (or a ⚠️ line if it failed).
No secret → alerts look exactly as before.

## 🎯 ข้อ A — Pullback to support (`pullback_scanner.py`)
Second intraday entry, on the **momentum list** instead of the gappers. Before the open,
`.github/workflows/momentum.yml` runs the whole-market momentum scan (same rules as the PC's
`portfolio_stage momentum`) and saves every *strong* stock (with or without a daily setup) to
`watchlists/momentum_YYYY-MM-DD.json` (market data only). The 5-min `--alert` run checks these stocks
09:50–15:40 ET (full Scanner B + ข้อ A 10:00–11:30, ข้อ A only before and after; cron-job.org must trigger
the alerts workflow every 5 min over that range), and the 30-min cycles check them too:

1. support = daily EMA9, EMA21 and the first-retest level, each only if yesterday closed above it
2. a 5-minute bar's low comes within 0.3×ATR14 of the level (may dip 0.5×ATR under it)
3. no 5-minute close more than 0.5×ATR under the level (= broken support)
4. within 6 bars of the touch, a 5-minute bar **closes above the previous bar's high** and above the level
   (bar ending 09:45–15:30 ET, entry no more than 1×ATR above the level)

Entry = that close · stop = lowest low since the touch (≥0.5 % room) · targets 1R/2R/3R · size from
`risk_per_trade_usd`. Settings: `"pullback"` in `trade_config.json`.
**One message per stock per day:** if a stock fires 🚨 and 🎯 in the same check they share one block; if it already
alerted on the other signal earlier, the new one is recorded but not sent (`state/pullback_<date>.txt`).
Alerts are frozen in `history/pullback_signals/` and scored at the EOD run like 🚨 (stop / 2R / close) into
`history/pullback_trades.csv`, with a "🎯 ข้อ A" block in the daily summary.

All Telegram messages from the scanners are in Thai.

# portfolio_stage — analyse every holding

Runs on **your computer** (slips and holdings stay local; `portfolio/`, `slips/`, `output/`, `cache/` and
`dime_values*.csv` are in `.gitignore` because this repo is public). All thresholds: **`config.yaml`**.

```bash
pip install -r requirements.txt
python -m portfolio_stage bootstrap dime_values.csv   # once: OPENING rows (shares = value ÷ last close)
python -m portfolio_stage ingest slips/               # Dime slips -> portfolio/trades.csv (needs ANTHROPIC_API_KEY in .env)
python -m portfolio_stage ingest slips/ --dry-run     # read + validate only
python -m portfolio_stage reconcile dime_values.csv   # ledger vs app, >2% -> ⚠️
python -m portfolio_stage run                         # -> output/YYYY-MM-DD/ (add --no-fundamentals for speed)
python -m unittest discover -s tests -v               # stage-decision tests
```

**Ledger — `portfolio/trades.csv`** (append-only, never edited): `trade_id, datetime, ticker, side, shares, price, fee, source_file`
with side `OPENING | BUY | SELL`. Holdings and average cost are recomputed from it every run.
`portfolio/meta.csv` (`ticker, group, quality`) is the only file you edit by hand.

**Ingest rules:** only Filled/สำเร็จ is recorded · unreadable or inconsistent values (amount ≠ shares×price,
price outside that day's range, unclear digits) go to `slips/review/` with a `.reason.txt` — nothing is guessed ·
duplicates (hash of datetime, ticker, side, shares, price) and slips dated before the OPENING snapshot go to
`slips/skipped/` · recorded slips go to `slips/done/` · API errors leave the file in place for the next run.

**Outputs:** `portfolio_stage.json` (per-ticker values + `null_reasons` for every null), `summary.md`, `alerts.md`
(stop broken vs last run's stop, stage change vs last run, opening gap ≥5% beyond SPY's gap (open vs previous close; pre-market price before the open), earnings within 5 trading days,
weight >5%, quality C >7%, support/resistance per level (broke S1, broke out over R1, reached TP1, newly within 0.5×ATR of S1/R1 — only what changed since the last run), missing data) and **"งบ & ข่าวใหญ่สัปดาห์นี้"**:
earnings reported since Monday (EPS vs estimate) or due within 7 days (before open / after close), and big
news from the last 7 days — only headlines about that stock that match an important-event keyword
(earnings, guidance, FDA, M&A, offering, lawsuit, rating change, CEO change, contract, buyback …), with
"stocks to buy"-style articles filtered out. A stock that moved ≥5% in a week with no such news is listed too.
Keyword lists: `events:` in `config.yaml`. ETFs are skipped. `--no-fundamentals` also skips this section.

**Less noise:** news, earnings and "moved ≥5% with no news" lines are sent only when new since the previous
run (upcoming earnings again the day before the report); headlines must name the stock and skip questions,
"X vs. Y" comparisons, previews and call transcripts (`events.exclude_keywords`); a support break is not
repeated when the same stock's stop broke.

**Upload files** (same folder): `portfolio_stage.json` = `{"meta": {as_of, spy_price, missing_tickers: [...]},
"tickers": {T: {p, value, stage (1–4), stage_days, flag, m50, m200, rsi, hi, lo, rs_score (1–99), levels {S1, S2,
R1, TP1}, quality {growth, profitability, consistency, balance_sheet, valuation} (0–5) — all five numbers or `null`
(ETFs / incomplete Yahoo data; partial scores go to `quality_partial`), …}}}` and `ohlc.json` =
`{"as_of", "tickers": {T: [["YYYY-MM-DD", o, h, l, c, v], …]}}` — 500 adjusted daily bars, oldest → newest
(last row = latest day), **SPY always included**.
`p` is exactly the last close in `ohlc.json`; `value` = shares × p. `holdings.csv` (ticker, shares, group,
quality letter) is rebuilt from the ledger at the repo root every run (gitignored).

**Swing fields** (per ticker, closed daily bars only — spec `scanner_prompt_swing.md`): `ema9`, `ema21`,
`avwap {value, anchor_date}` (VWAP from the lowest Low of the last 126 bars), `prev_high`, `prev_low2`,
`gaps_open [{bot, top, date}]` (≤2 unfilled up-gaps below the price), `base_tight {hl, contr, reclaim, ok}`,
`first_retest {level, date}`, `ret_1m/3m/6m` (%), `ret_rank_top_pct` (1–100 vs the whole-market universe).

**Momentum leaders** (`output/<date>/momentum.md` + `.json`, second Telegram message): every `run` scans all
US common stocks (Scanner A's list; Yahoo quotes pre-filter: price ≥ $3, 3-month avg $ volume ≥ $5M), ranks
the average of ret 1m/3m/6m, then keeps: any ret ≥ 30 %, rank top 10 %, 20-day avg $ volume ≥ $20M,
price ≥ $5, weekly Stage 2, and only those with a setup today (base tight or first retest) — buy > `prev_high`,
stop `prev_low2`. Strong stocks without a setup are listed once at the end of momentum.md as a watch list.
`python -m portfolio_stage momentum [--telegram]` runs the scan alone; `run --no-universe` skips it.
Settings: `universe:` and `momentum:` in `config.yaml`.

**Header card & valuation** (in `portfolio_stage.json`): per ticker `valuation {target_mean, target_low,
target_high, analysts, recommendation, upside_pct, label}` (Yahoo analyst targets; label Bargain ≥30 % upside ·
Undervalued ≥10 % · Fair ≥−10 % · Overvalued ≥−25 % · Premium; needs ≥3 analysts — `valuation:` in config.yaml) and
`pe`, `forward_pe`, `ps`. `meta.summary`: stocks / cash / total in USD and THB (Yahoo THB=X), cost, unrealized and
realized P/L, change today and over ~1 month; `meta.history`: `actual` (from the ledger), `backcast` (today's
holdings at past prices — not the account's real past) and `snapshots` (one row per run, `portfolio/history.csv`).
Cash comes from **`portfolio/cash.csv`** (`account, currency, amount, as_of, note`; USD or THB) — edit it when your
balances change.

**Stop:** nearest support below the price (swing lows, SMA50/200, 52-week low and the 20-day low) minus 1×ATR14,
but never more than 3×ATR14 below the price (`levels.max_stop_atr_mult`); `stop_basis` says which rule set it.

**Sector rotation** (`meta.sectors`, Telegram once a week): 11 SPDR sector ETFs + SMH vs SPY on weekly closes —
excess return over 1/4/13 weeks, `rs_ratio` / `rs_momentum` and a quadrant (Leading · Weakening · Lagging ·
Improving, like an RRG chart), a 52-week `tail` for the chart, and your portfolio weight in each sector (holdings are
mapped by Yahoo sector; semiconductor industries -> SMH; ETFs -> other). Settings: `sectors:` in config.yaml.

**Stock detail** (per ticker, refreshed weekly): `profile {long_name, sector, industry, exchange, country, website}`,
`margins {fcf_margin_pct, op_margin_ttm_pct, gross_margin_ttm_pct, op_margin_fy_pct, op_margin_prev_fy_pct,
op_margin_change_pts}`, `quality_pct` (average of the four business scores, valuation excluded),
`financials {quarterly|annual: {income|balance|cashflow: {periods, line: [...]}}}` (newest first) and
`insider {transactions, buys_6m, sells_6m, net_shares_6m, net_value_6m}`.

**Real cost (`portfolio/cost_basis.csv`):** the ledger starts from a value snapshot (28 Oct), so its OPENING price is
that day's close, not what you paid. Put your Dime average cost per share (USD) in `avg_cost`; it replaces the
OPENING price when holdings are computed (trades.csv is never rewritten), so `avg_cost`, `unrealized_pct`, cost and
P/L become real. Each row says `cost_source` (`dime` / `opening snapshot`); `meta.cost_basis` lists tickers still
on the snapshot. New holdings are added to the file with a blank cost automatically.

**`last_bar_complete`:** true when the latest bar belongs to a closed session — after 16:00 ET, on non-trading days,
and on pre-market runs (no bar for today yet, so yesterday's is final). False only when the data already has a
bar dated today while the market is open, or when Yahoo's bar for a closed session is still missing.

**Accumulation tracker** (`accumulate` per ticker, weekly; alert "🧺 Accumulation" only when the state changes):
for a stock that fell ≥25 % from its 52-week peak — `falling` (still making lows, or weekly RSI hasn't been < 30 in
26 weeks) → `base` (selling exhausted, no new low for 6 weeks, range ≤ 35 % = Stage 1: start accumulating) →
`breakout` (weekly close above the base, retest held above the base low, price within 5 % of the base high: add) →
`stage2` (full position). Also `ema200w` / `dist_ema200w_pct` (weekly EMA200 = last support; needs 200 weeks, so
daily history is now 5 years), `rsi_w`, `rsi_w_min`, peak/low/drawdown, base high/low/width, breakout week and `why`.
Settings: `accumulate:` in config.yaml. Rules, not advice.

**Weekly gate for adding** (`add_gate`, `daily_entry` per ticker): the weekly view decides *whether* adding to a
holding is allowed (weekly Stage 2, or accumulate `base` / `breakout`); the daily buy points (`first_retest`,
`base_tight`) only say *when*. `daily_entry = {signal, shown, hidden_reason}` — a daily signal on a stock that is
still falling / topping is kept but marked `shown: false` with the reason.

**Trading book:** real-money swing trades get their own ledger so they never mix with the investment portfolio:
`python -m portfolio_stage ingest slips/trade --book trade` (also `bootstrap` / `reconcile --book trade`) ->
`portfolio/trade_book/trades.csv`. `run` analyses the investment book only.

**Late Yahoo data:** after the close, `run` checks that the benchmark (SPY) has a bar for the session that just
ended; if not it waits and re-downloads (`data.stale_retries` x `stale_wait_seconds`, 3 x 2 min). Still missing ->
`meta.last_bar_complete: false`, `meta.stale_reason`, and a "do not upload" line in the terminal and Telegram.
`meta.data_through` always shows the date of the latest bar.

**Validation:** `tools/validate_output.py` (from the rebalance page; its criteria are never changed here). Every `run`
then calls `python tools/validate_output.py output/<date> holdings.csv` automatically and saves the output
to `output/<date>/validate.txt`. Exit code ≠ 0, or the script missing → the FAIL lines are printed in a box,
the **first line of `alerts.md`** (and of the Telegram message) becomes `⛔ ห้ามอัปโหลด — DO NOT UPLOAD …`,
and `run` exits with code 3. No FAIL → OK to upload.

### Daily alerts to Telegram (every morning)
`python -m portfolio_stage run --telegram` sends `alerts.md` to the scanner's Telegram bot (same `.env`):
most important first (stop broken → stage change → gap → earnings → weights → near levels → missing data).
If the run fails, a ❌ message is sent instead, so a broken run is never silent. Options: `telegram:` in `config.yaml`.

Schedule it on your PC (portfolio data never leaves your computer):
```powershell
powershell -ExecutionPolicy Bypass -File .\schedule_portfolio.ps1      # Tue–Sat 07:00 Bangkok
Start-ScheduledTask -TaskName "Portfolio Stage"                         # test now
```
The task runs `run_portfolio.bat` (log: `output\portfolio_run.log`), wakes the PC if needed, and runs as soon as
possible if the PC was off at 07:00.
