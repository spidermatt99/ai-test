"""Download Bloomberg XBTUSD daily OHLC using the local Terminal API."""

import csv
from datetime import date, timedelta
from pathlib import Path
from time import monotonic

import blpapi


TICKER = "XBTUSD Curncy"
START = date(2009, 1, 3)  # Bitcoin genesis; don't assume a Bloomberg coverage date.
OUT = Path(__file__).resolve().parent
FIELDS = ("PX_OPEN", "PX_HIGH", "PX_LOW", "PX_LAST")
OHLC_COLUMNS = ("date", "open_usd", "high_usd", "low_usd", "close_usd", "open_to_low_pct")
CLOSE_COLUMNS = ("date", "close_usd", "prior_date", "prior_close_usd", "change_usd", "change_pct")


def fetch_prices(end):
    options = blpapi.SessionOptions()
    options.setServerHost("localhost")
    options.setServerPort(8194)
    session = blpapi.Session(options)
    try:
        if not session.start() or not session.openService("//blp/refdata"):
            raise RuntimeError("Could not open Bloomberg Terminal reference data service")
        request = session.getService("//blp/refdata").createRequest("HistoricalDataRequest")
        request.append("securities", TICKER)
        for field in FIELDS:
            request.append("fields", field)
        request.set("startDate", START.strftime("%Y%m%d"))
        request.set("endDate", end.strftime("%Y%m%d"))
        request.set("periodicitySelection", "DAILY")
        request.set("nonTradingDayFillOption", "ALL_CALENDAR_DAYS")
        request.set("nonTradingDayFillMethod", "NIL_VALUE")
        session.sendRequest(request)
        prices = {}
        deadline = monotonic() + 90
        while monotonic() < deadline:
            event = session.nextEvent(1000)
            for message in event:
                if message.hasElement("responseError") or message.messageType() in (
                    "RequestFailure", "SessionTerminated", "SessionStartupFailure"
                ):
                    raise RuntimeError(str(message))
                if not message.hasElement("securityData"):
                    continue
                data = message.getElement("securityData")
                if data.hasElement("securityError") or data.getElement("fieldExceptions").numValues():
                    raise RuntimeError(str(data))
                for item in data.getElement("fieldData").values():
                    values = tuple(
                        item.getElementAsFloat(field) if item.hasElement(field, excludeNullElements=True)
                        else None for field in FIELDS
                    )
                    if any(value is not None for value in values):
                        day = item.getElementAsDatetime("date")
                        prices[date(day.year, day.month, day.day)] = values
            if event.eventType() == blpapi.Event.RESPONSE:
                if not prices:
                    raise RuntimeError(f"Bloomberg returned no historical prices for {TICKER}")
                return prices
        raise TimeoutError("Timed out waiting for Bloomberg historical data")
    finally:
        session.stop()


def write_csv(filename, columns, rows, round_columns=()):
    with (OUT / filename).open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([
                round(value, 10) if value is not None and index in round_columns else value
                for index, value in enumerate(row)
            ])


def main():
    # Omit today's potentially incomplete daily bar.
    end = date.today() - timedelta(days=1)
    prices = fetch_prices(end)
    ohlc = []
    for day, (open_, high, low, close) in sorted(prices.items()):
        pct = 100 * (low - open_) / open_ if open_ and low is not None else None
        ohlc.append((day, open_, high, low, close, pct))
    drops = sorted((row for row in ohlc if row[5] is not None and row[5] < 0),
                   key=lambda row: row[5])
    write_csv("xbtusd_daily_ohlc.csv", OHLC_COLUMNS, ohlc, round_columns=(5,))
    write_csv("xbtusd_top_20_open_to_low_drops.csv", OHLC_COLUMNS, drops[:20], round_columns=(5,))
    complete = sum(all(value is not None for value in row[1:5]) for row in ohlc)
    usable = [row for row in ohlc if row[5] is not None]
    print(f"{TICKER}: requested {START} to {end}; received {len(ohlc):,} price rows "
          f"from {ohlc[0][0]} to {ohlc[-1][0]} ({complete:,} complete OHLC)")
    if usable:
        print(f"Open-to-low is available on {len(usable):,} dates, from {usable[0][0]} to {usable[-1][0]}")

    closes = {day: values[3] for day, values in prices.items() if values[3] is not None}
    rows = []
    for day, close in sorted(closes.items()):
        prior_date = day - timedelta(days=1)
        prior = closes.get(prior_date)
        change = close - prior if prior is not None else None
        pct = 100 * change / prior if prior else None
        rows.append((day, close, prior_date if prior is not None else None, prior, change, pct))
    write_csv("xbtusd_daily.csv", CLOSE_COLUMNS, rows, round_columns=(4, 5))
    for label, index in [("usd", 4), ("pct", 5)]:
        ranked = sorted((row for row in rows if row[index] is not None),
                        key=lambda row: abs(row[index]), reverse=True)[:20]
        write_csv(f"xbtusd_top_20_{label}_moves.csv", CLOSE_COLUMNS, ranked, round_columns=(4, 5))


if __name__ == "__main__":
    main()
