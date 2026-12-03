"""Fetch the official NSE corporate-action ledger used by the EDL.

This is deliberately separate from the ScanX earnings-event fallback.  NSE is
the source of record for corporate actions; ScanX result announcements are
handled by ``fetch_corporate_actions.py`` because they are a different feed.
"""

from datetime import date, datetime, timedelta
import gzip
from hashlib import sha256
import json
import os
import re
import time

import requests

from pipeline_utils import BASE_DIR, load_json, resource_path, save_json


PAGE_URL = "https://www.nseindia.com/companies-listing/corporate-filings-actions?tabIndex=equity"
API_URL = "https://www.nseindia.com/api/corporates-corporateActions"
SCANX_CORP_ACTION_URL = "https://ow-static-scanx.dhan.co/staticscanx/corporate_action"
NEXUSJOURNAL_CORP_ACTION_URL = "https://www.nexusjournal.co.in/data/nse-corporate-actions.json"
DEFAULT_FROM = "2018-01-01"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"

CATEGORY_RULES = (
    ("split", r"face value split|sub[ -]?division|stock split"),
    ("bonus", r"\bbonus\b"),
    ("capital-reduction", r"capital reduction|reduction of capital"),
    ("consolidation", r"\bconsolidat(?:e|ion)"),
    ("demerger", r"de[ -]?merger"),
    ("merger", r"\bmerger\b"),
    ("amalgamation", r"\bamalgamat"),
    ("scheme", r"scheme|arrangement"),
    ("rights", r"\brights?\b"),
    ("buyback", r"\bbuy[ -]?back\b"),
    ("dividend", r"\b(?:dividend|dividned|divdend|div)\b"),
    ("conversion", r"\bconvers(?:ion|ion of|e)"),
)
MANUAL_CATEGORIES = {"capital-reduction", "demerger", "merger", "amalgamation", "scheme", "conversion"}


def iso_today():
    return date.today().isoformat()


def nse_date(value):
    return date.fromisoformat(value).strftime("%d-%m-%Y")


def parse_nse_date(value):
    value = str(value or "").strip()
    for pattern in ("%d-%b-%Y", "%d-%B-%Y"):
        try:
            return datetime.strptime(value, pattern).date().isoformat()
        except ValueError:
            pass
    return None


def categories_for(subject):
    return [category for category, pattern in CATEGORY_RULES if re.search(pattern, subject, flags=re.I)]


def adjustment_for(subject, categories):
    components = []
    if "split" in categories or "consolidation" in categories:
        match = re.search(
            r"from\s+(?:rs\.?|re\.?)?\s*(\d+(?:\.\d+)?)\s*\/?-?\s*(?:per share)?\s*to\s+(?:rs\.?|re\.?)?\s*(\d+(?:\.\d+)?)",
            subject,
            flags=re.I,
        )
        if match:
            old, new = map(float, match.groups())
            if old > 0 and new > 0:
                components.append((old / new, f"face value {old:g} to {new:g}"))
    if "bonus" in categories and not re.search(r"ncrps|debenture|warrant", subject, flags=re.I):
        match = re.search(r"\bbonus\s*[-:]?\s*(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)", subject, flags=re.I)
        if match:
            issued, held = map(float, match.groups())
            if issued > 0 and held > 0:
                components.append(((held + issued) / held, f"bonus {issued:g}:{held:g}"))

    expected = int("split" in categories or "consolidation" in categories) + int("bonus" in categories)
    automatic = all(category in {"split", "bonus", "consolidation", "dividend"} for category in categories)
    if expected and automatic and len(components) == expected:
        share_factor = 1.0
        for factor, _ in components:
            share_factor *= factor
        return {
            "mode": "deterministic",
            "shareFactor": round(share_factor, 10),
            "priceFactor": round(1 / share_factor, 10),
            "basis": "; ".join(basis for _, basis in components),
        }
    if any(category in MANUAL_CATEGORIES for category in categories):
        return {"mode": "manual-review"}
    return {"mode": "context-only"}


def stable_id(action):
    return sha256("|".join((action["symbol"], action.get("isin", ""), action["exDate"], action["subject"])).encode()).hexdigest()[:20]


def _scraper_api_key():
    return (os.getenv("NSE_CORPORATE_ACTIONS_SCRAPER_API_KEY") or os.getenv("SCRAPER_API_KEY") or "").strip()


def fetch_nse_actions(from_date, to_date, session=None, proxy_key=None):
    session = session or requests.Session()
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*", "Referer": PAGE_URL}
    proxy_key = _scraper_api_key() if proxy_key is None else proxy_key.strip()

    def request_url(url, params=None):
        if not proxy_key:
            return session.get(url, params=params, headers=headers, timeout=60)
        prepared = requests.Request("GET", url, params=params).prepare().url
        return session.get("https://api.scraperapi.com/", params={
            "api_key": proxy_key, "url": prepared, "country_code": "in", "device_type": "desktop", "keep_headers": "true",
        }, headers=headers, timeout=60)

    page = request_url(PAGE_URL)
    page.raise_for_status()
    response = request_url(API_URL, {
        "index": "equities", "from_date": nse_date(from_date), "to_date": nse_date(to_date),
    })
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list):
        raise ValueError("NSE corporate-actions response was not a list")
    return payload


def normalize_actions(rows):
    actions = []
    for row in rows:
        if str(row.get("series") or "").strip().upper() != "EQ":
            continue
        subject = " ".join(str(row.get("subject") or "").split())
        categories = categories_for(subject)
        symbol = str(row.get("symbol") or "").strip().upper()
        ex_date = parse_nse_date(row.get("exDate"))
        if not symbol or not ex_date or not categories:
            continue
        action = {
            "symbol": symbol,
            "company": str(row.get("comp") or "").strip(),
            "isin": str(row.get("isin") or "").strip().upper(),
            "series": "EQ",
            "categories": categories,
            "subject": subject,
            "exDate": ex_date,
            "recordDate": parse_nse_date(row.get("recDate")),
            "faceValue": _finite_number(row.get("faceVal")),
            "adjustment": adjustment_for(subject, categories),
        }
        actions.append({"id": stable_id(action), **action})
    return sorted({action["id"]: action for action in actions}.values(), key=lambda action: (action["exDate"], action["symbol"], action["id"]))


def _finite_number(value):
    try:
        number = float(value)
        return number if number == number and abs(number) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _package_outputs(actions, from_date, to_date, generated_at=None, raw_count=None, source=API_URL):
    generated_at = generated_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    counts = {category: sum(category in action["categories"] for action in actions)
              for category, _ in CATEGORY_RULES}
    runtime = [action for action in actions if action["adjustment"]["mode"] != "context-only"]
    full = {
        "version": 1,
        "source": source,
        "generated_at": generated_at,
        "range": {"from": from_date, "to": to_date},
        "counts": {"raw_nse_rows": raw_count, "retained_actions": len(actions), "categories": counts},
        "actions": actions,
    }
    adjustments = {
        "version": 1,
        "source": source,
        "revision": sha256(json_bytes(runtime)).hexdigest(),
        "generated_at": generated_at,
        "range": full["range"],
        "actions": runtime,
    }
    return full, adjustments


def build_outputs(rows, from_date, to_date, generated_at=None):
    return _package_outputs(normalize_actions(rows), from_date, to_date, generated_at=generated_at, raw_count=len(rows))


def json_bytes(value):
    import json
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode()


def _scanx_subject(row):
    act = str(row.get("act_type") or "").strip().upper()
    note = str(row.get("note") or "").strip()
    if act == "SPLIT" and ":" in note:
        new_fv, old_fv = [part.strip() for part in note.split(":", 1)]
        return f"Face Value Split (Sub-Division) - From Rs {old_fv}/- Per Share To Rs {new_fv}/- Per Share"
    if act == "BONUS" and ":" in note:
        return f"Bonus {note}"
    if act == "DIVIDEND" and note and note.upper() != "NA":
        div_type = str(row.get("div_type") or "").strip()
        prefix = f"{div_type} " if div_type and div_type.upper() != "NA" else ""
        return f"{prefix}Dividend - Rs {note} Per Share"
    return " ".join(str(row.get("remarks") or row.get("desc") or act).split())


def _merge_cached_actions(from_date, to_date, incoming_actions, source, generated_at=None, raw_count=None):
    with gzip.open(resource_path("nse_corporate_actions.json.gz"), "rt", encoding="utf-8") as handle:
        cached = json.load(handle)
    actions = [
        a for a in (cached.get("actions") or [])
        if isinstance(a, dict) and from_date <= str(a.get("exDate") or "") <= to_date
    ]
    seen = {a.get("id") or stable_id(a) for a in actions}
    added = 0
    for item in incoming_actions:
        if not isinstance(item, dict):
            continue
        ex_date = str(item.get("exDate") or "")
        if not (from_date <= ex_date <= to_date):
            continue
        action_id = item.get("id") or stable_id(item)
        if action_id in seen:
            continue
        actions.append(item if "id" in item else {"id": action_id, **item})
        seen.add(action_id)
        added += 1
    actions.sort(key=lambda a: (a["exDate"], a["symbol"], a["id"]))
    full, adjustments = _package_outputs(
        actions,
        from_date,
        to_date,
        generated_at=generated_at or cached.get("generated_at"),
        raw_count=raw_count if raw_count is not None else (cached.get("counts") or {}).get("raw_nse_rows"),
        source=source,
    )
    return full, adjustments, added


def _merge_scanx_corporate_actions(from_date, to_date):
    scan_from = max(from_date, (date.today() - timedelta(days=30)).isoformat())
    incoming = []
    if scan_from <= to_date:
        res = requests.post(
            SCANX_CORP_ACTION_URL,
            json={"data": {"from_date": scan_from, "to_date": to_date}},
            headers={"User-Agent": USER_AGENT, "Origin": "https://scanx.dhan.co", "Referer": "https://scanx.dhan.co/"},
            timeout=30,
        )
        res.raise_for_status()
        for row in res.json().get("data") or []:
            if str(row.get("exch") or "").strip().upper() != "NSE":
                continue
            symbol = str(row.get("sym") or "").strip().upper()
            ex_date = str(row.get("ex_date") or "")[:10]
            subject = _scanx_subject(row)
            categories = categories_for(subject)
            if not symbol or len(ex_date) != 10 or not categories:
                continue
            rec_date = str(row.get("rec_date") or "")[:10]
            incoming.append({
                "symbol": symbol,
                "company": str(row.get("disp") or "").strip(),
                "isin": str(row.get("isin") or "").strip().upper(),
                "series": "EQ",
                "categories": categories,
                "subject": subject,
                "exDate": ex_date,
                "recordDate": rec_date if len(rec_date) == 10 else None,
                "faceValue": None,
                "adjustment": adjustment_for(subject, categories),
            })
    full, adjustments, added = _merge_cached_actions(
        from_date, to_date, incoming, source=f"{API_URL} + {SCANX_CORP_ACTION_URL}"
    )
    print(f"Merged {added} NSE actions from ScanX corporate_action fallback (total={len(full['actions'])}, runtime={len(adjustments['actions'])}).")
    return full, adjustments


def _fetch_nexusjournal_corporate_actions(from_date, to_date):
    res = requests.get(NEXUSJOURNAL_CORP_ACTION_URL, headers={"User-Agent": USER_AGENT}, timeout=30)
    res.raise_for_status()
    payload = res.json()
    incoming = [
        a for a in (payload.get("actions") or [])
        if isinstance(a, dict) and from_date <= str(a.get("exDate") or "") <= to_date
    ]
    if not incoming:
        raise ValueError("nexusjournal.co.in corporate-actions response had no actions in range")
    full, adjustments, added = _merge_cached_actions(
        from_date,
        to_date,
        incoming,
        source=payload.get("source") or NEXUSJOURNAL_CORP_ACTION_URL,
        generated_at=payload.get("generated_at") or payload.get("generatedAt"),
        raw_count=(payload.get("counts") or {}).get("raw_nse_rows"),
    )
    print(f"Merged {added} NSE actions from nexusjournal.co.in fallback (total={len(full['actions'])}, runtime={len(adjustments['actions'])}).")
    return full, adjustments


def _fetch_and_build(from_date, to_date, proxy_key=None):
    rows = fetch_nse_actions(from_date, to_date, proxy_key=proxy_key)
    if not isinstance(rows, list) or not rows:
        raise ValueError("NSE corporate-actions response was empty")
    return build_outputs(rows, from_date, to_date)


def main():
    from_date = os.getenv("NSE_CORPORATE_ACTIONS_FROM", DEFAULT_FROM)
    to_date = os.getenv("NSE_CORPORATE_ACTIONS_TO", (date.today() + timedelta(days=365)).isoformat())
    source_file = os.getenv("NSE_CORPORATE_ACTIONS_SOURCE_FILE", "").strip()
    if source_file:
        source = load_json(source_file)
        rows = source.get("actions", source) if isinstance(source, dict) else source
        if isinstance(source, dict) and source.get("source") == API_URL:
            save_json("nse_corporate_actions.json", source)
            runtime = {key: source.get(key) for key in ("version", "source", "generated_at", "range")}
            runtime_actions = [action for action in source.get("actions", []) if action.get("adjustment", {}).get("mode") != "context-only"]
            runtime.update({"revision": sha256(json_bytes(runtime_actions)).hexdigest(), "actions": runtime_actions})
            save_json("nse_corporate_action_adjustments.json", runtime)
            return True
        if not isinstance(rows, list) or not rows:
            raise ValueError("NSE corporate-actions source was empty; preserving published data")
        full, adjustments = build_outputs(rows, from_date, to_date)
    else:
        try:
            full, adjustments = _fetch_and_build(from_date, to_date, proxy_key="")
        except (requests.RequestException, ValueError) as exc:
            print(f"NSE corporate-actions fetch failed ({exc}); trying ScanX corporate_action fallback")
            fallbacks = [
                ("ScanX", lambda: _merge_scanx_corporate_actions(from_date, to_date)),
                ("nexusjournal.co.in", lambda: _fetch_nexusjournal_corporate_actions(from_date, to_date)),
            ]
            if _scraper_api_key():
                fallbacks.append(("ScraperAPI", lambda: _fetch_and_build(from_date, to_date)))
            for label, loader in fallbacks:
                try:
                    full, adjustments = loader()
                    save_json("nse_corporate_actions.json", full)
                    save_json("nse_corporate_action_adjustments.json", adjustments)
                    return True
                except Exception as fb_exc:
                    print(f"{label} fallback failed ({fb_exc})")
            print("All live fallbacks failed; preserving cached .json.gz data")
            for name in ("nse_corporate_actions.json", "nse_corporate_action_adjustments.json"):
                with gzip.open(resource_path(f"{name}.gz"), "rt", encoding="utf-8") as handle:
                    save_json(name, json.load(handle))
            return True
    save_json("nse_corporate_actions.json", full)
    save_json("nse_corporate_action_adjustments.json", adjustments)
    print(f"Saved {len(full['actions'])} official NSE corporate actions; {len(adjustments['actions'])} runtime actions.")
    return True


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
