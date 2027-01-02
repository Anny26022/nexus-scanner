import sys
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fetch_nse_delivery_data import expected_session, fetch_session_bhavcopy

IST = ZoneInfo("Asia/Kolkata")


def file_for(day):
    return {"as_of_date": day, "file_name": f"sec_bhavdata_full_{day}.csv"}, [{"symbol": "X"}], [{"symbol": "X"}]


class SessionBhavcopyTests(unittest.TestCase):
    def test_expects_today_only_after_the_close_of_a_session_day(self):
        self.assertEqual(expected_session(datetime(2026, 12, 17, 17, 30, tzinfo=IST)), "2026-12-17")
        self.assertIsNone(expected_session(datetime(2026, 12, 17, 15, 0, tzinfo=IST)))
        self.assertIsNone(expected_session(datetime(2026, 12, 19, 17, 30, tzinfo=IST)))  # Saturday

    def test_waits_for_the_days_file_when_nse_is_late(self):
        files = iter(["2026-12-16", "2026-12-16", "2026-12-17"])
        sleeps = []
        metadata, _, _ = fetch_session_bhavcopy("2026-12-17", fetch=lambda: file_for(next(files)),
                                                sleep=sleeps.append, clock_now=lambda: 0)
        self.assertEqual(metadata["as_of_date"], "2026-12-17")
        self.assertEqual(len(sleeps), 2)

    def test_fails_instead_of_republishing_the_previous_session(self):
        times = iter([0, 0, 60 * 30])
        with self.assertRaisesRegex(RuntimeError, "2026-12-17 full bhavcopy"):
            fetch_session_bhavcopy("2026-12-17", fetch=lambda: file_for("2026-12-16"), sleep=lambda _: None,
                                   clock_now=lambda: next(times), wait_minutes=25)

    def test_takes_the_newest_file_when_no_session_is_due(self):
        calls = []
        metadata, _, _ = fetch_session_bhavcopy(None, fetch=lambda: calls.append(1) or file_for("2026-12-18"),
                                                sleep=self.fail)
        self.assertEqual((metadata["as_of_date"], len(calls)), ("2026-12-18", 1))


if __name__ == "__main__":
    unittest.main()
