import json
import re

import requests

from pipeline_utils import get_headers


def user_agent_headers():
    return {"User-Agent": get_headers()["User-Agent"]}


def get_build_id(page_url):
    """Fetch the current Dhan Next.js build id from any rendered Dhan page."""
    try:
        response = requests.get(page_url, headers=user_agent_headers(), timeout=10)
        match = re.search(r'"buildId":"([^"]+)"', response.text)
        return match.group(1) if match else None
    except Exception:
        return None


def get_next_data(build_id, page_path, timeout=15, params=None):
    if not build_id:
        return {}
    url = f"https://dhan.co/_next/data/{build_id}/{page_path}.json"
    try:
        response = requests.get(url, headers=user_agent_headers(), params=params, timeout=timeout)
        return response.json() if response.status_code == 200 else {}
    except Exception:
        return {}


def get_next_data_pages(build_id, page_path, list_key="listData", fetcher=None, retries=2):
    """Fetch all paginated Next.js pages when `totalPages` > 1, retrying and failing on incomplete or duplicate pages."""
    fetch = fetcher or get_next_data
    first = {}
    for _ in range(retries + 1):
        candidate = fetch(build_id, page_path)
        if isinstance(candidate, dict) and candidate:
            first = candidate
            break
    if not first and build_id:
        raise RuntimeError(f"Failed to fetch first page for {page_path}")
    page_props = first.get("pageProps", {}) if isinstance(first, dict) else {}
    items = list(page_props.get(list_key, []) or [])
    prev_page_items = items
    try:
        total_pages = max(1, int(page_props.get("totalPages") or 1))
    except (TypeError, ValueError):
        total_pages = 1
    for page in range(2, total_pages + 1):
        page_items = None
        for _ in range(retries + 1):
            more = fetch(build_id, page_path, params={"page": page})
            more_props = more.get("pageProps", {}) if isinstance(more, dict) else {}
            candidate = more_props.get(list_key)
            if isinstance(candidate, list) and candidate and candidate != prev_page_items:
                page_items = candidate
                break
        if not page_items:
            raise RuntimeError(f"Incomplete Next.js pagination for {page_path}: page {page}/{total_pages} missing or duplicate")
        items.extend(page_items)
        prev_page_items = page_items
    return items


def get_embedded_next_data(page_url, timeout=15):
    try:
        from bs4 import BeautifulSoup

        response = requests.get(page_url, headers=user_agent_headers(), timeout=timeout)
        soup = BeautifulSoup(response.text, "html.parser")
        script = soup.find("script", id="__NEXT_DATA__")
        return json.loads(script.string) if script else {}
    except Exception:
        return {}


def find_nested_list(obj, predicate):
    if isinstance(obj, list) and obj and predicate(obj):
        return obj
    if isinstance(obj, dict):
        for value in obj.values():
            result = find_nested_list(value, predicate)
            if result:
                return result
    return None
