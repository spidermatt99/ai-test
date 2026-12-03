import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compare_ant_intraday import Bar, compare, summarize, validate_bars

UTC = timezone.utc
START = datetime(2025, 1, 2, 14, 29, tzinfo=UTC)


def bar(stamp, close=100, trades=1):
    return Bar(stamp, close, close, close, close, 1, trades)


class ComparisonTests(unittest.TestCase):
    def test_no_fill_and_basis_sign(self):
        opening = START + timedelta(minutes=1)
        rows = compare({START: bar(START, 98), opening: bar(opening, 101)},
                       {opening: bar(opening)}, START, START + timedelta(minutes=3), opening)
        self.assertIsNone(rows[0]['stock_close'])
        self.assertIsNone(rows[0]['basis_bps'])
        self.assertEqual(rows[1]['basis_usd'], 1)
        self.assertAlmostEqual(rows[1]['basis_bps'], 100)
        self.assertIsNone(rows[2]['perp_close'])
        self.assertIsNone(rows[2]['stock_close'])

    def test_confirmed_open_excludes_earlier_stock_basis(self):
        opening = START + timedelta(minutes=1, seconds=17)
        p = {START: bar(START), START + timedelta(minutes=1): bar(START + timedelta(minutes=1))}
        rows = compare(p, p, START, START + timedelta(minutes=2), opening)
        self.assertIsNone(rows[0]['basis_bps'])
        self.assertEqual(rows[1]['basis_bps'], 0)
        summary = summarize(rows, p, p, opening, 10)
        # The candle spanning the opening is NOT a pre-opening candle.
        self.assertEqual(summary['perp_lead_in']['last_complete_pre_open_minute_utc'], START)
        self.assertEqual(summary['minutes_to_first_touch_from_reference'], 0)

    def test_invalid_or_duplicate_bars(self):
        with self.assertRaises(ValueError):
            validate_bars([bar(START), bar(START)], START, START + timedelta(minutes=2))
        with self.assertRaises(ValueError):
            validate_bars([bar(START, float('nan'))], START, START + timedelta(minutes=2))
        self.assertEqual(validate_bars([bar(START, trades=0)], START, START + timedelta(minutes=2)), {})

    def test_no_stock_is_valid_but_no_convergence(self):
        rows = compare({START: bar(START)}, {}, START, START + timedelta(minutes=1), None)
        summary = summarize(rows, {START: bar(START)}, {}, None, 10)
        self.assertEqual(summary['matched_minutes'], 0)
        self.assertIsNone(summary['first_minute_within_threshold'])
        self.assertIsNone(summary['perp_lead_in'])

    def test_full_offline_cli(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            raw = [{'t': int((START + timedelta(minutes=i)).timestamp()*1000),
                    's': 'xyz:ANT', 'i': '1m', 'o': str(p), 'h': str(p), 'l': str(p),
                    'c': str(p), 'v': '1', 'n': 1} for i, p in enumerate([98, 101, 100.05])]
            (root / 'perp.json').write_text(json.dumps(raw))
            with (root / 'stock.csv').open('w', newline='') as stream:
                writer = csv.writer(stream)
                writer.writerow(['time_utc', 'open', 'high', 'low', 'close', 'volume', 'trades'])
                for i in [1, 2]:
                    writer.writerow([(START + timedelta(minutes=i)).isoformat(), 100, 100, 100, 100, 1, 1])
            script = Path(__file__).resolve().parents[1] / 'compare_ant_intraday.py'
            result = subprocess.run([sys.executable, str(script), '--date', '2025-01-02',
                                     '--bbg-security', 'TEST Equity', '--timezone', 'UTC',
                                     '--start', '14:29', '--end', '14:33',
                                     '--perp-json', str(root / 'perp.json'),
                                     '--bbg-csv', str(root / 'stock.csv'), '--out', str(root / 'out')],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            summary = json.loads((root / 'out' / 'summary.json').read_text())
            self.assertEqual(summary['weekday'], 'Thursday')
            self.assertEqual(summary['matched_minutes'], 2)
            self.assertEqual(summary['minutes_to_first_touch_from_reference'], 1)
            self.assertAlmostEqual(summary['last_matched_minute']['basis_bps'], 5)
            with (root / 'out' / 'comparison_1m.csv').open(newline='') as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[0]['stock_close'], '')
            self.assertEqual(rows[3]['perp_close'], '')
            ET.parse(root / 'out' / 'comparison.svg')


if __name__ == '__main__':
    unittest.main()
