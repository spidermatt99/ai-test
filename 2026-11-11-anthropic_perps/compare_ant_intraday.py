"""Compare Hyperliquid trade candles with Bloomberg Desktop API trade bars.

Python 3.10+. No pandas/charting dependency; outputs CSV, JSON and SVG.
Live Bloomberg access requires a compatible blpapi installation and logged-in Terminal.
See compare_ant_intraday.md for setup, assumptions and examples.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import html
import json
import math
from pathlib import Path
import sys
import time as clock
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc
MINUTE = timedelta(minutes=1)


@dataclass(frozen=True)
class Bar:
    time: datetime  # UTC minute START; close is the last trade inside that minute.
    open: float
    high: float
    low: float
    close: float
    volume: float
    trades: int | None


def iso(value):
    return value.isoformat() if isinstance(value, datetime) else value


def parse_timestamp(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError(f"CSV timestamps must have an explicit UTC offset: {value}")
    return stamp.astimezone(UTC)


def validate_bars(bars, start, end):
    result = {}
    for bar in bars:
        if not start <= bar.time < end:
            continue
        if bar.time.second or bar.time.microsecond:
            raise ValueError(f"Expected minute-start timestamps, got {bar.time}")
        values = (bar.open, bar.high, bar.low, bar.close)
        if not all(math.isfinite(v) and v > 0 for v in values):
            raise ValueError(f"Invalid prices at {bar.time}: {values}")
        if not (bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high):
            raise ValueError(f"Inconsistent OHLC at {bar.time}")
        if not math.isfinite(bar.volume) or bar.volume < 0:
            raise ValueError(f"Invalid volume at {bar.time}")
        if bar.time in result:
            raise ValueError(f"Duplicate minute {bar.time}")
        # Zero-trade rows must not become apparent executable price observations.
        if bar.trades == 0:
            continue
        result[bar.time] = bar
    return result


def fetch_perp(coin, start, end, out, cached=None):
    payload = {"type": "candleSnapshot", "req": {
        "coin": coin, "interval": "1m", "startTime": int(start.timestamp() * 1000),
        "endTime": int(end.timestamp() * 1000) - 1,
    }}
    if cached:
        raw = json.loads(cached.read_text(encoding="utf-8"))
    else:
        request = Request("https://api.hyperliquid.xyz/info",
                          data=json.dumps(payload).encode(),
                          headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=60) as response:
            raw = json.load(response)
    (out / "hyperliquid_raw.json").write_text(json.dumps(raw, indent=2), encoding="utf-8")
    if not isinstance(raw, list):
        raise RuntimeError(f"Unexpected Hyperliquid response: {raw!r}")
    bars = []
    for row in raw:
        if row.get("s", coin) != coin or row.get("i", "1m") != "1m":
            raise ValueError("Cached Hyperliquid file contains another symbol or interval")
        bars.append(Bar(datetime.fromtimestamp(row["t"] / 1000, UTC),
                        *[float(row[key]) for key in ("o", "h", "l", "c", "v")],
                        int(row["n"])))
    return validate_bars(bars, start, end)


def read_bbg_csv(path, start, end):
    with path.open(newline="", encoding="utf-8-sig") as stream:
        bars = [Bar(parse_timestamp(row["time_utc"]),
                    *[float(row[key]) for key in ("open", "high", "low", "close", "volume")],
                    int(row["trades"]) if row.get("trades") else None)
                for row in csv.DictReader(stream)]
    return validate_bars(bars, start, end)


def fetch_bloomberg(security, start, end, host, port, timeout, out):
    try:
        import blpapi
    except ImportError as exc:
        raise RuntimeError("Install Bloomberg's blpapi package in a supported Python "
                           "environment, or supply --bbg-csv. See compare_ant_intraday.md.") from exc
    options = blpapi.SessionOptions()
    options.setServerHost(host)
    options.setServerPort(port)
    session = blpapi.Session(options)
    messages, bars = [], []
    try:
        if not session.start():
            raise RuntimeError("Cannot start Bloomberg session. Is Terminal logged in on this PC?")
        if not session.openService("//blp/refdata"):
            raise RuntimeError("Cannot open Bloomberg //blp/refdata")
        request = session.getService("//blp/refdata").createRequest("IntradayBarRequest")
        request.set("security", security)
        request.set("eventType", "TRADE")
        request.set("interval", 1)
        # Bloomberg request datetimes are UTC, passed without Python tzinfo.
        request.set("startDateTime", start.replace(tzinfo=None))
        request.set("endDateTime", (end - timedelta(microseconds=1)).replace(tzinfo=None))
        request.set("gapFillInitialBar", False)
        session.sendRequest(request)
        deadline = clock.monotonic() + timeout
        while True:
            if clock.monotonic() >= deadline:
                raise TimeoutError("Bloomberg request timed out; no automatic retry was made")
            event = session.nextEvent(1000)
            for message in event:
                messages.append(str(message))
                if message.hasElement("responseError"):
                    raise RuntimeError(f"Bloomberg response error: {message.getElement('responseError')}")
                if message.messageType() in (blpapi.Name("RequestFailure"),
                                             blpapi.Name("SessionTerminated"),
                                             blpapi.Name("SessionStartupFailure")):
                    raise RuntimeError(f"Bloomberg failure: {message}")
                if not message.hasElement("barData"):
                    continue
                data = message.getElement("barData")
                if data.hasElement("securityError"):
                    raise RuntimeError(f"Bloomberg security error: {data.getElement('securityError')}")
                ticks = data.getElement("barTickData")
                for i in range(ticks.numValues()):
                    item = ticks.getValueAsElement(i)
                    stamp = item.getElementAsDatetime("time")
                    stamp = stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)
                    bars.append(Bar(stamp,
                                    *[item.getElementAsFloat(k) for k in
                                      ("open", "high", "low", "close", "volume")],
                                    item.getElementAsInteger("numEvents")
                                    if item.hasElement("numEvents") else None))
            if event.eventType() == blpapi.Event.RESPONSE:
                break
    finally:
        session.stop()
        (out / "bloomberg_messages.txt").write_text("\n\n".join(messages), encoding="utf-8")
    return validate_bars(bars, start, end)


def write_bars(path, bars):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["time_utc", "open", "high", "low", "close", "volume", "trades"])
        for stamp, bar in sorted(bars.items()):
            writer.writerow([stamp.isoformat(), bar.open, bar.high, bar.low,
                             bar.close, bar.volume, bar.trades])


def compare(perp, stock, start, end, opening):
    rows = []
    stamp = start
    opening_minute = opening.replace(second=0, microsecond=0) if opening else None
    while stamp < end:
        p, s = perp.get(stamp), stock.get(stamp)
        # No basis before a user-supplied opening, even if BBG contains earlier prints.
        paired = p is not None and s is not None and (opening_minute is None or stamp >= opening_minute)
        rows.append({"time_utc": stamp.isoformat(),
                     "perp_close": p.close if p else None,
                     "stock_close": s.close if s else None,
                     "basis_usd": p.close - s.close if paired else None,
                     "basis_bps": (p.close / s.close - 1) * 10000 if paired else None,
                     "perp_trades": p.trades if p else None,
                     "stock_trades": s.trades if s else None})
        stamp += MINUTE
    return rows


def summarize(rows, perp, stock, opening, threshold):
    paired = [r for r in rows if r["basis_bps"] is not None]
    hit = next((r for r in paired if abs(r["basis_bps"]) <= threshold), None)
    before = [bar for stamp, bar in sorted(perp.items()) if opening and stamp + MINUTE <= opening]
    lead = None
    if before:
        lead = {"first_available_minute_utc": before[0].time,
                "first_available_close": before[0].close,
                "last_complete_pre_open_minute_utc": before[-1].time,
                "last_complete_pre_open_close": before[-1].close,
                "close_to_close_change_pct": (before[-1].close / before[0].close - 1) * 100,
                "note": "Window-dependent trade-close change; no funding or fees."}
    return {"perp_minutes": len(perp), "stock_minutes": len(stock),
            "matched_minutes": len(paired), "missing_perp_minutes": len(rows) - len(perp),
            "missing_stock_minutes": len(rows) - len(stock),
            "first_observed_stock_minute_utc": min(stock) if stock else None,
            "opening_reference_utc": opening, "perp_lead_in": lead,
            "first_matched_minute": paired[0] if paired else None,
            "last_matched_minute": paired[-1] if paired else None,
            "mean_absolute_basis_bps": sum(abs(r["basis_bps"]) for r in paired) / len(paired) if paired else None,
            "threshold_bps": threshold, "first_minute_within_threshold": hit,
            "threshold_note": "First touch only, NOT sustained convergence or an executable spread.",
            "minutes_to_first_touch_from_reference":
                (parse_timestamp(hit["time_utc"]) - opening.replace(second=0, microsecond=0)).total_seconds() / 60
                if hit and opening else None}


def chart(path, rows, start, end, opening, tz, title, opening_label):
    width, height, left, right = 1200, 750, 100, 30
    pw = width - left - right
    x = lambda stamp: left + (stamp - start).total_seconds() / (end - start).total_seconds() * pw
    esc = html.escape
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
           '<rect width="100%" height="100%" fill="white"/>',
           '<g font-family="Arial,sans-serif" fill="#172033">',
           f'<text x="{left}" y="28" font-size="19">{esc(title)}</text>',
           f'<text x="{left}" y="50" font-size="12">One-minute TRADE closes; minute-start labels; no forward fill. Times: {esc(str(tz))}.</text>',
           f'<text x="{left}" y="73" fill="#2563eb">Perp</text>',
           f'<text x="{left+90}" y="73" fill="#ea580c">Stock (Bloomberg)</text>']
    for keys, top, panel_height, label in [
        (("perp_close", "stock_close"), 100, 325, "USD / share"),
        (("basis_bps",), 495, 145, "Perp premium / discount (bps)"),
    ]:
        values = [r[k] for r in rows for k in keys if r[k] is not None]
        if keys == ("basis_bps",):
            values.append(0)
        low, high = (min(values), max(values)) if values else (-1, 1)
        pad = (high - low) * .1 or 1
        low, high = low - pad, high + pad
        y = lambda value: top + (high - value) / (high - low) * panel_height
        svg.append(f'<text x="{left}" y="{top-10}" font-size="12">{label}</text>')
        for i in range(5):
            value = low + (high - low) * i / 4
            py = y(value)
            svg.extend([f'<path d="M {left} {py:.2f} H {width-right}" stroke="#e5e7eb"/>',
                        f'<text x="{left-10}" y="{py+4:.2f}" text-anchor="end" font-size="11">{value:,.2f}</text>'])
        for key in keys:
            color = {"perp_close": "#2563eb", "stock_close": "#ea580c", "basis_bps": "#059669"}[key]
            points = []
            for r in rows + [{key: None}]:
                if r[key] is None:
                    if points:
                        svg.append(f'<polyline points="{" ".join(points)}" fill="none" stroke="{color}" stroke-width="1.7"/>')
                        points = []
                    continue
                px, py = x(parse_timestamp(r["time_utc"])), y(r[key])
                points.append(f"{px:.2f},{py:.2f}")
                tip = f'{r["time_utc"]} | {key} = {r[key]:.4f}'
                svg.append(f'<circle cx="{px:.2f}" cy="{py:.2f}" r="1.5" fill="{color}"><title>{esc(tip)}</title></circle>')
        if opening:
            px = x(opening)
            svg.append(f'<path d="M {px:.2f} {top} V {top+panel_height}" stroke="#64748b" stroke-dasharray="5 4"/>')
    for i in range(9):
        stamp = start + (end - start) * i / 8
        svg.append(f'<text x="{x(stamp):.2f}" y="665" text-anchor="middle" font-size="11">{stamp.astimezone(tz):%H:%M}</text>')
    note = f'{opening_label}: {opening.astimezone(tz).isoformat()}' if opening else 'No stock trades returned; opening reference unavailable.'
    svg.extend([f'<text x="{left}" y="699" font-size="12">{esc(note)}</text>',
                f'<text x="{left}" y="721" font-size="11">Matched-minute trade closes are not simultaneous quotes. Missing minutes break lines; positive basis means perp above stock.</text>',
                '</g></svg>'])
    path.write_text("\n".join(svg), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, type=date.fromisoformat, help="Explicit session date YYYY-MM-DD")
    parser.add_argument("--bbg-security", required=True, help="Exact verified Bloomberg security identifier")
    parser.add_argument("--coin", default="xyz:ANT")
    parser.add_argument("--timezone", default="America/New_York")
    parser.add_argument("--start", default="00:00", type=time.fromisoformat)
    parser.add_argument("--end", default="16:00", type=time.fromisoformat)
    parser.add_argument("--stock-open", type=time.fromisoformat, help="Verified first stock trade time in --timezone; optional")
    parser.add_argument("--threshold-bps", type=float, default=10)
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=8194)
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--perp-json", type=Path, help="Read cached Hyperliquid candleSnapshot response")
    parser.add_argument("--bbg-csv", type=Path, help="Read normalized Bloomberg bars instead of contacting Terminal")
    args = parser.parse_args()
    try:
        tz = UTC if args.timezone == "UTC" else ZoneInfo(args.timezone)
    except ZoneInfoNotFoundError:
        parser.error("Timezone database unavailable; install tzdata (python -m pip install tzdata)")
    if any(t and t.tzinfo is not None for t in (args.start, args.end, args.stock_open)):
        parser.error("Use local clock times without UTC offsets; set --timezone separately")
    if args.start.second or args.start.microsecond or args.end.second or args.end.microsecond:
        parser.error("--start and --end must be whole minutes")
    if not 0 <= args.threshold_bps < float("inf") or not 0 < args.timeout < float("inf"):
        parser.error("Threshold must be finite/nonnegative and timeout finite/positive")
    local = lambda t: datetime.combine(args.date, t, tzinfo=tz).astimezone(UTC)
    start, requested_end = local(args.start), local(args.end)
    if requested_end <= start:
        parser.error("--end must follow --start on the same local date")
    end = min(requested_end, datetime.now(UTC).replace(second=0, microsecond=0))
    if end <= start:
        parser.error("No completed minutes in the requested window yet")
    opening = local(args.stock_open) if args.stock_open else None
    if opening and not start <= opening < end:
        parser.error("--stock-open must lie within the completed comparison window")
    out = args.out or Path("data") / f"ant_comparison_{args.date}"
    out.mkdir(parents=True, exist_ok=True)
    # Fail on Bloomberg setup errors before making the public Hyperliquid request.
    stock = read_bbg_csv(args.bbg_csv, start, end) if args.bbg_csv else fetch_bloomberg(
        args.bbg_security, start, end, args.host, args.port, args.timeout, out)
    perp = fetch_perp(args.coin, start, end, out, args.perp_json)
    if not perp:
        raise RuntimeError("No perp trade candles returned. Check the symbol and Hyperliquid's rolling "
                           "1-minute retention (most recent ~5,000 candles); older data requires an archive.")
    warnings = ["Verify that the selected Bloomberg security and perp both quote USD per comparable share.",
                "Bloomberg TRADE bars follow the selected security/feed trade eligibility rules; "
                "a composite is not necessarily the official primary-exchange opening price."]
    if not opening:
        opening = min(stock) if stock else None
        opening_label = "First returned stock bar (minute, NOT verified official opening)"
        warnings.append("Without --stock-open the reference is the first returned stock minute, "
                        "not independently verified IPO/opening-auction time; the window may start late.")
    else:
        opening_label = "User-supplied verified first trade"
    if not stock:
        warnings.append("No stock bars returned: check identifier, entitlements, listing status and date. No basis calculated.")
    if end < requested_end:
        warnings.append("Session is partial: excluded future and currently incomplete minutes.")
    if min(perp) > start:
        warnings.append("Perp begins after requested start: may reflect no trades, listing time, or retention loss.")
    rows = compare(perp, stock, start, end, opening)
    for row in rows:
        row["time_local"] = parse_timestamp(row["time_utc"]).astimezone(tz).isoformat()
    write_bars(out / "perp_1m.csv", perp)
    write_bars(out / "stock_1m.csv", stock)
    with (out / "comparison_1m.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    summary = {"coin": args.coin, "bbg_security": args.bbg_security,
               "session_date": str(args.date), "weekday": args.date.strftime("%A"),
               "timezone": str(tz), "start_utc": start, "end_exclusive_utc": end,
               "requested_end_exclusive_utc": requested_end,
               "generated_utc": datetime.now(UTC), "opening_reference_type": opening_label,
               "sources": {"perp": str(args.perp_json) if args.perp_json else "Hyperliquid candleSnapshot",
                           "stock": str(args.bbg_csv) if args.bbg_csv else "Bloomberg Desktop IntradayBarRequest TRADE"},
               "warnings": warnings, **summarize(rows, perp, stock, opening, args.threshold_bps)}
    (out / "summary.json").write_text(json.dumps(summary, indent=2, default=iso), encoding="utf-8")
    chart(out / "comparison.svg", rows, start, end, opening, tz,
          f"{args.coin} vs {args.bbg_security} | {args.date} ({args.date:%A})", opening_label)
    print(f"Wrote {out.resolve()}\nMatched trade minutes: {summary['matched_minutes']}")
    for warning in warnings:
        print(f"NOTE: {warning}")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, TimeoutError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
