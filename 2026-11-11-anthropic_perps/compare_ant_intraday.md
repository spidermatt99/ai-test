# ANT: one-minute perp versus Bloomberg stock comparison

[`compare_ant_intraday.py`](compare_ant_intraday.py) compares Hyperliquid `xyz:ANT` **trade closes** against Bloomberg Desktop API **TRADE** bars. It does not fetch historical perp marks or oracle prices, and it does not assume prices will converge.

## Before running

1. Choose the **exact Thursday date**. The script requires `--date` rather than guessing. It accepts any session date and records its weekday.
2. Verify the **full Bloomberg identifier** in Terminal, including the relevant market/exchange code and `Equity`. `ANT US Equity` below is an **illustration, not a verified identifier or listing**. Select the primary-exchange series if that is the intended comparison; a US composite can include eligible trades from multiple venues. Bloomberg is the data source, not itself the exchange's official opening-price authority.
3. Confirm the instrument is the intended listed share, its currency is USD, and XYZ's contract still references the same per-share unit across listing. This script does no currency conversion, split adjustment or capitalization normalization.
4. Run on the PC with a logged-in Bloomberg Terminal and Desktop API access, normally `localhost:8194`. Bloomberg subscriptions/data entitlements must permit intraday history for this security. This agent has **not** accessed your Terminal or verified the identifier, listing date, or trading start.

### Python setup

Use a Python version/architecture supported by Bloomberg's current API distribution. The rest of the script supports Python 3.10+.

```powershell
python -m pip install --index-url https://blpapi.bloomberg.com/repository/releases/python/simple/ blpapi
python -m pip install tzdata
```

Alternatively install `blpapi` using your organization's supported Bloomberg API setup. `tzdata` supplies IANA timezones on Windows when the OS does not provide them. No pandas, matplotlib, paid third-party data service or Hyperliquid credentials are required.

## Run

PowerShell example with deliberately explicit placeholders:

```powershell
$sessionDate = "YYYY-MM-DD"           # Replace with the intended Thursday
$security = "ANT US Equity"           # Replace/confirm in Bloomberg Terminal
python compare_ant_intraday.py --date $sessionDate --bbg-security $security
```

Default window is **00:00 through 16:00 America/New_York**, with the end exclusive. Extend the lead-in or narrow the window using local clock times:

```powershell
python compare_ant_intraday.py --date $sessionDate --bbg-security $security --start 04:00 --end 16:00 --threshold-bps 10
```

For an IPO, do **not** substitute 09:30 for the actual first trade. If you have verified the first primary-exchange trade occurred at 11:42:17 local time, for example:

```powershell
python compare_ant_intraday.py --date $sessionDate --bbg-security $security --stock-open 11:42:17
```

The example time is illustrative. Otherwise the script marks the **first returned stock bar's minute**, explicitly labelled as **not a verified official opening**. That first bar could reflect a later window start or an earlier eligible print on the selected feed. One-minute bars cannot establish the exact second or official auction status; use exchange-qualified tick data/auction records to verify those.

If run during a session, output stops before the currently incomplete minute. Rerunning refreshes output; there is no background polling or live subscription. The supplied opening time must already lie within the completed observation window.

## Outputs

Default directory: `data/ant_comparison_YYYY-MM-DD/` (override with `--out`). Rerunning in the same directory replaces the corresponding outputs, so use distinct output directories for separate runs.

- **`comparison.svg`** — standalone two-panel chart: USD/share prices, then perp premium/discount in basis points. Open in a browser or embed in Obsidian.
- **`comparison_1m.csv`** — full minute grid, UTC/local minute-start timestamps, both closes, dollar basis, basis in bps, and trade counts. Unmatched values remain blank.
- **`summary.json`** — first/last matched gaps, mean absolute gap, first touch inside the selected threshold, and the perp's close-to-close lead-in move over available complete pre-opening minutes. Includes provenance and caveats.
- **`perp_1m.csv`**, **`stock_1m.csv`** — normalized OHLCV source bars with trade counts.
- **`hyperliquid_raw.json`**, **`bloomberg_messages.txt`** — raw source responses for API runs. Treat Bloomberg outputs according to your license; do not redistribute without permission. Offline CSV runs do not create fresh Bloomberg API messages.

Formula:

```text
basis_usd = perp_minute_close - stock_minute_close
basis_bps = 10,000 × (perp_minute_close / stock_minute_close - 1)
```

Positive means the perp trades above stock. A 10-bps threshold means a 0.10% absolute difference. The first touch is **not sustained convergence**; the chart and the later observations must be examined. No stock line or basis is manufactured before stock trades become available, and no missing/no-trade minutes are forward-filled. Missing observations break chart lines. With a user-supplied opening, any stock bars before its minute remain visible as source observations but are excluded from basis calculations.

Both sources' candles are aligned by **minute start**. A 10:00 bar contains trades inside that minute; its close is not known at 10:00:00. The last trades on each venue can occur at different seconds, even in the same minute. This is a descriptive matched-minute comparison, **not synchronized quotes or an executable arbitrage spread**. A marker inside an opening minute does not give that minute's close second-level precision. Entirely pre-opening candles only are used for the lead-in move.

## History limitation: collect promptly

Hyperliquid's candle endpoint exposes only approximately the **most recent 5,000 candles per interval**. For a continuously active market, 5,000 one-minute candles is about 3.5 days. Repeated requests with older start times do not bypass that rolling retention. Download Thursday's one-minute data promptly (ideally Thursday/Friday); once expired, you need a previously saved file or another historical archive. The existing daily/hourly files cannot reconstruct one-minute prices. Bloomberg intraday availability also depends on history retention and entitlements.

A truncated/sparse response can be hard to distinguish from minutes without trades. The script warns when the first perp observation is later than the requested start, preserves missing minutes, and reports observation counts; it does not claim to certify complete history.

## Reuse downloaded bars / test offline

```powershell
python compare_ant_intraday.py --date $sessionDate --bbg-security $security --perp-json data/ant_comparison_YYYY-MM-DD/hyperliquid_raw.json --bbg-csv data/ant_comparison_YYYY-MM-DD/stock_1m.csv --out data/ant_recheck
python -m unittest discover -s tests -v
```

`--perp-json` expects the original Hyperliquid `candleSnapshot` JSON list. `--bbg-csv` expects `time_utc,open,high,low,close,volume,trades`, with explicit timestamp offsets and minute-start labels. `trades` may be blank if unavailable. CSV input is assumed already to represent actual, unfilled trade bars for the exact requested security; verify provenance yourself. The script does not validate a CSV's security identifier against Bloomberg. Both cache options together avoid all network/API access.
