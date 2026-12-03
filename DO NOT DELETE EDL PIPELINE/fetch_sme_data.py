"""Fetch the NSE SME universe used to classify scanner securities."""

import gzip
import json
import sys
import time

import requests

from pipeline_utils import resource_path, save_json


OUTPUT_FILE = "sme_market_data.json"
CACHE_FILE = "sme_market_data.json.gz"
HOME_URL = "https://www.nseindia.com"
API_URL = "https://www.nseindia.com/api/NextApi/apiClient/marketWatchApi?functionName=getSmeData"
PAGE_URL = "https://www.nseindia.com/market-data/sme-market"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _fetch_live_sme_data():
    session = requests.Session()
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json,text/plain,*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": PAGE_URL,
    }
    page_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    session.get(HOME_URL, headers=page_headers, timeout=20)
    session.get(PAGE_URL, headers=page_headers, timeout=20)
    response = session.get(API_URL, headers=headers, timeout=30)
    response.raise_for_status()
    rows = response.json().get("data", {}).get("data", [])
    cleaned = [
        {
            "Symbol": row.get("symbol"),
            "Series": row.get("series"),
            "Identifier": row.get("identifier"),
            "CompanyName": row.get("companyName"),
        }
        for row in rows
        if row.get("symbol")
    ]
    if not cleaned:
        raise ValueError("NSE SME endpoint returned no securities")
    return cleaned


def _load_cached_sme_data():
    cached_path = resource_path(CACHE_FILE)
    with gzip.open(cached_path, "rt", encoding="utf-8") as handle:
        rows = json.load(handle)
    if not isinstance(rows, list) or not any(isinstance(r, dict) and r.get("Symbol") for r in rows):
        raise ValueError(f"Cached {CACHE_FILE} is empty or invalid")
    return rows


def fetch_sme_data():
    last_error = None
    for attempt in range(2):
        try:
            cleaned = _fetch_live_sme_data()
            save_json(OUTPUT_FILE, cleaned)
            print(f"Successfully saved {len(cleaned)} NSE SME securities to {OUTPUT_FILE}")
            return True
        except Exception as exc:
            last_error = exc
            if attempt == 0:
                time.sleep(2)

    print(f"::warning::NSE SME live fetch failed ({last_error}); falling back to cached {CACHE_FILE}")
    cleaned = _load_cached_sme_data()
    save_json(OUTPUT_FILE, cleaned)
    print(f"Loaded {len(cleaned)} cached NSE SME securities into {OUTPUT_FILE}")
    return True


if __name__ == "__main__":
    try:
        sys.exit(0 if fetch_sme_data() else 1)
    except Exception as exc:
        print(f"NSE SME fetch failed: {exc}")
        sys.exit(1)
