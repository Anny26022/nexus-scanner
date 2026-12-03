"""Fetch the NSE SME universe used to classify scanner securities."""

import csv
import gzip
import json
import sys
from datetime import datetime, timedelta, timezone
from io import StringIO

import requests

from nse_delivery import HISTORICAL_FILE_URL, NSE_HEADERS
from pipeline_utils import resource_path, save_json


OUTPUT_FILE = "sme_market_data.json"
CACHE_FILE = "sme_market_data.json.gz"
API_URL = "https://www.nseindia.com/api/NextApi/apiClient/marketWatchApi?functionName=getSmeData"
PAGE_URL = "https://www.nseindia.com/market-data/sme-market"


def _merge_archive_bhavcopy(by_symbol: dict[str, dict]) -> None:
    archive_session = requests.Session()
    archive_session.headers.update({"User-Agent": NSE_HEADERS["User-Agent"], "Accept": "text/csv,text/plain,*/*"})
    today_ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    for offset in range(8):
        day = today_ist - timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        res = archive_session.get(HISTORICAL_FILE_URL.format(date=day.strftime("%d%m%Y")), timeout=60)
        if res.status_code == 404:
            continue
        res.raise_for_status()
        for row in csv.DictReader(StringIO(res.content.decode("utf-8-sig"))):
            sym = (row.get("SYMBOL") or "").strip().upper()
            series = (row.get(" SERIES") or row.get("SERIES") or "").strip().upper()
            if not sym:
                continue
            if series in ("SM", "ST"):
                entry = by_symbol.get(sym) or {"Symbol": sym, "Series": series, "Identifier": sym, "CompanyName": ""}
                entry["Series"] = series
                by_symbol[sym] = entry
            elif series in ("EQ", "BE", "BZ"):
                by_symbol.pop(sym, None)
        return


def fetch_sme_data():
    session = requests.Session()
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json,text/plain,*/*", "Referer": PAGE_URL}
    try:
        session.get(PAGE_URL, headers=headers, timeout=30)
        response = session.get(API_URL, headers=headers, timeout=30)
        response.raise_for_status()
        rows = response.json().get("data", {}).get("data", [])
        cleaned = [
            {"Symbol": row.get("symbol"), "Series": row.get("series"),
             "Identifier": row.get("identifier"), "CompanyName": row.get("companyName")}
            for row in rows if row.get("symbol")
        ]
        if not cleaned:
            raise ValueError("NSE SME endpoint returned no securities")
    except requests.RequestException as exc:
        print(f"NSE SME live fetch failed ({exc}); merging archive bhavcopy with {CACHE_FILE}")
        with gzip.open(resource_path(CACHE_FILE), "rt", encoding="utf-8") as handle:
            cached = json.load(handle)
        by_symbol = {
            r["Symbol"].strip().upper(): r for r in cached if isinstance(r, dict) and r.get("Symbol")
        }
        if not by_symbol:
            raise ValueError(f"Cached {CACHE_FILE} is empty or invalid")
        try:
            _merge_archive_bhavcopy(by_symbol)
        except requests.RequestException as archive_exc:
            print(f"Archive bhavcopy merge skipped ({archive_exc}); using cached {CACHE_FILE}")
        cleaned = list(by_symbol.values())
    save_json(OUTPUT_FILE, cleaned)
    print(f"Successfully saved {len(cleaned)} NSE SME securities to {OUTPUT_FILE}")
    return True


if __name__ == "__main__":
    try:
        sys.exit(0 if fetch_sme_data() else 1)
    except Exception as exc:
        print(f"NSE SME fetch failed: {exc}")
        sys.exit(1)
