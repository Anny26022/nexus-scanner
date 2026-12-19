"""Stage NSE's newest full-universe delivery bhavcopy for the EDL pipeline."""

import os
import time
from pathlib import Path
from datetime import datetime, time as clock
from zoneinfo import ZoneInfo

from nse_delivery import fetch_latest_full_bhavcopy
from ohlcv_utils import is_nse_session_day, nse_now
from pipeline_utils import BASE_DIR, save_json


OUTPUT_FILE = Path(BASE_DIR) / "nse_delivery_data.json"
NSE_CLOSE = clock(15, 30)
# The runner stops a script after 30 minutes; a run that still finds an older file fails, and the scheduler
# (nexus-gh-cron) retries it 30 minutes later.
WAIT_MINUTES = 25
POLL_SECONDS = 300


def expected_session(now=None):
    """Today's date once NSE has closed on a session day; None before the close or on a day without a session."""
    instant = nse_now(now)
    if is_nse_session_day(instant) and instant.time() >= NSE_CLOSE:
        return instant.date().isoformat()
    return None


def fetch_session_bhavcopy(expected, fetch=fetch_latest_full_bhavcopy, sleep=time.sleep, clock_now=time.monotonic,
                           wait_minutes=WAIT_MINUTES):
    """NSE's newest full bhavcopy, waiting for `expected`'s file when NSE hasn't published it yet.

    NSE sometimes publishes the day's file after the run starts (17 Dec 2026: 18:25 IST). Taking the older file then
    republished the previous session as a success, so the scheduler never retried. Failing instead keeps the last
    release live and lets the retry pick up the day's file.
    """
    deadline = clock_now() + wait_minutes * 60
    while True:
        metadata, records, ohlcv_records = fetch()
        if not expected or metadata["as_of_date"] >= expected:
            return metadata, records, ohlcv_records
        if clock_now() >= deadline:
            raise RuntimeError(
                f"NSE has not published the {expected} full bhavcopy yet (newest: {metadata['as_of_date']}); "
                "failing so the run is retried instead of republishing the previous session."
            )
        print(f"NSE's newest full bhavcopy is for {metadata['as_of_date']}; waiting for {expected}...", flush=True)
        sleep(POLL_SECONDS)


def main():
    wait_minutes = float(os.environ.get("EDL_BHAVCOPY_WAIT_MINUTES", WAIT_MINUTES))
    metadata, records, ohlcv_records = fetch_session_bhavcopy(expected_session(), wait_minutes=wait_minutes)
    save_json(OUTPUT_FILE, {
        **metadata,
        "retrieved_at": datetime.now(ZoneInfo("Asia/Kolkata")).isoformat(),
        "records": records,
        "ohlcv_records": ohlcv_records,
    }, ensure_ascii=False)
    print(
        f"Saved {len(records)} delivery and {len(ohlcv_records)} OHLCV rows from {metadata['file_name']} "
        f"for {metadata['as_of_date']}."
    )
    return True


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
