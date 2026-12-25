#!/usr/bin/env python3
"""Refresh the dynamic-answers JSON used by civics test study apps.

Sources:
- Congress.gov API for current members of Congress (Senators by state, Reps by
  state+district). Requires the CONGRESS_API_KEY environment variable (free key
  from https://api.congress.gov/sign-up/).
- Wikipedia for current governors (one parse per state).
- Hand-maintained federal officials (President, VP, Speaker, Chief Justice)
  in this script's FEDERAL_OFFICIALS dict — updated by humans when they
  change. We *could* scrape whitehouse.gov but the structure is brittle and
  these positions change rarely.

Output:
    docs/v1/dynamic-answers.json

Run locally:
    CONGRESS_API_KEY=... python3 scripts/refresh_civics_answers.py
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import requests
except ImportError:
    print("ERROR: requests not installed. Run: pip install requests", file=sys.stderr)
    sys.exit(2)


REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_PATH = REPO_ROOT / "docs" / "v1" / "dynamic-answers.json"

CONGRESS_API = "https://api.congress.gov/v3"

# Hand-maintained. Update on the rare occasion these change.
FEDERAL_OFFICIALS: Dict[str, Any] = {
    "president": {
        "name": "Donald J. Trump",
        "accepted": ["Donald J. Trump", "Donald Trump", "Trump"],
        "party": "Republican",
    },
    # Deliberately not "vice_president": app versions up to 2.2.0 apply that key to
    # any question mentioning the vice president, which replaces the answer to
    # 2008 Q31 (who becomes President if both can no longer serve). Those
    # versions ignore this key and use their bundled answers instead.
    "current_vice_president": {
        "name": "JD Vance",
        "accepted": ["JD Vance", "Vance", "J.D. Vance"],
    },
    "speaker_of_house": {
        "name": "Mike Johnson",
        "accepted": ["Mike Johnson", "Johnson", "James Michael Johnson"],
    },
    "chief_justice": {
        "name": "John Roberts",
        "accepted": ["John Roberts", "John G. Roberts, Jr.", "Roberts"],
    },
}

# 50 states + DC + territories the test treats as states.
US_STATES = [
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
]

# States with one House seat. Congress.gov omits the district for their member;
# the app looks the seat up as district "0".
AT_LARGE_STATES = {"AK", "DE", "ND", "SD", "VT", "WY"}

# Congress.gov returns full state names (e.g. "Massachusetts"); the payload
# and the app use 2-letter codes.
STATE_NAME_TO_CODE = {
    "Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR",
    "California": "CA", "Colorado": "CO", "Connecticut": "CT",
    "Delaware": "DE", "Florida": "FL", "Georgia": "GA", "Hawaii": "HI",
    "Idaho": "ID", "Illinois": "IL", "Indiana": "IN", "Iowa": "IA",
    "Kansas": "KS", "Kentucky": "KY", "Louisiana": "LA", "Maine": "ME",
    "Maryland": "MD", "Massachusetts": "MA", "Michigan": "MI",
    "Minnesota": "MN", "Mississippi": "MS", "Missouri": "MO",
    "Montana": "MT", "Nebraska": "NE", "Nevada": "NV",
    "New Hampshire": "NH", "New Jersey": "NJ", "New Mexico": "NM",
    "New York": "NY", "North Carolina": "NC", "North Dakota": "ND",
    "Ohio": "OH", "Oklahoma": "OK", "Oregon": "OR", "Pennsylvania": "PA",
    "Rhode Island": "RI", "South Carolina": "SC", "South Dakota": "SD",
    "Tennessee": "TN", "Texas": "TX", "Utah": "UT", "Vermont": "VT",
    "Virginia": "VA", "Washington": "WA", "West Virginia": "WV",
    "Wisconsin": "WI", "Wyoming": "WY",
}


def _get_api_key() -> str:
    key = os.environ.get("CONGRESS_API_KEY", "").strip()
    if not key:
        print("ERROR: CONGRESS_API_KEY env var is required.", file=sys.stderr)
        sys.exit(2)
    return key


def _accepted_names(full_name: str) -> List[str]:
    """Build accepted-answer variants for a person's name."""
    full_name = full_name.strip()
    if not full_name:
        return []
    out = [full_name]
    # Last name only (everything after final space, ignoring suffix)
    parts = full_name.replace(",", "").split()
    if len(parts) >= 2:
        # Strip common suffixes from the tail when extracting surname
        tail = parts[-1]
        if tail.lower() in {"jr.", "sr.", "ii", "iii", "iv"} and len(parts) >= 3:
            surname = parts[-2]
        else:
            surname = parts[-1]
        if surname not in out:
            out.append(surname)
    return out


def fetch_current_congress(api_key: str) -> Dict[str, Any]:
    """Return {state: {senators: [...], reps_by_district: {num: name}}}."""
    by_state: Dict[str, Dict[str, Any]] = {
        s: {"senators": [], "reps_by_district": {}} for s in US_STATES
    }

    # Paginate. As of 2026 the current congress is the 119th. We let the API
    # pick the current one via `currentMember=true`.
    offset = 0
    limit = 250
    while True:
        params = {
            "api_key": api_key,
            "currentMember": "true",
            "format": "json",
            "limit": limit,
            "offset": offset,
        }
        resp = requests.get(f"{CONGRESS_API}/member", params=params, timeout=30)
        resp.raise_for_status()
        payload = resp.json()
        members = payload.get("members", [])
        if not members:
            break
        for m in members:
            raw_state = (m.get("state") or "").strip()
            # API returns full names ("Ohio"); accept 2-letter codes too.
            state = STATE_NAME_TO_CODE.get(raw_state, raw_state.upper())
            if state not in by_state:
                continue
            name = m.get("name", "").strip()
            # API returns names as "Last, First". Convert to "First Last".
            if "," in name:
                last, first = [p.strip() for p in name.split(",", 1)]
                display = f"{first} {last}"
            else:
                display = name
            terms = m.get("terms", {}).get("item", [])
            chamber = (terms[-1].get("chamber") if terms else "") or ""
            if chamber.lower().startswith("senate"):
                by_state[state]["senators"].append({
                    "name": display,
                    "accepted": _accepted_names(display),
                })
            elif chamber.lower().startswith("house"):
                district = m.get("district")
                if district is None and state in AT_LARGE_STATES:
                    district = 0
                if district is not None:
                    by_state[state]["reps_by_district"][str(district)] = {
                        "name": display,
                        "accepted": _accepted_names(display),
                    }
        if len(members) < limit:
            break
        offset += limit
        # Be polite.
        time.sleep(0.25)

    # Sort senators by name for deterministic output
    for s in by_state.values():
        s["senators"].sort(key=lambda x: x["name"])
    return by_state


def fetch_governors() -> Dict[str, Dict[str, Any]]:
    """Scrape Wikipedia for the current list of governors.

    Returns {state_code: {name, accepted}}.

    NOTE: Wikipedia HTML changes occasionally. If this breaks we should fall
    back to the previous run's data rather than emitting empty governor info.
    """
    try:
        from bs4 import BeautifulSoup  # type: ignore
    except ImportError:
        print("WARN: beautifulsoup4 not installed; skipping governor scrape.", file=sys.stderr)
        return {}

    url = "https://en.wikipedia.org/wiki/List_of_current_United_States_governors"
    resp = requests.get(url, headers={"User-Agent": "civics-officials-refresher/1.0"}, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    # The page contains a sortable wikitable. Find the first one and parse.
    table = soup.find("table", class_="wikitable")
    if not table:
        print("WARN: governor table not found.", file=sys.stderr)
        return {}

    out: Dict[str, Dict[str, Any]] = {}
    for row in table.find_all("tr"):
        cells = row.find_all(["th", "td"])
        if len(cells) < 3:
            continue
        # First cell typically has the state name as a link. Wikipedia appends
        # sub-links like "Alabama (list)" — keep only the part before "(".
        state_text = cells[0].get_text(" ", strip=True).split("(")[0].strip()
        code = STATE_NAME_TO_CODE.get(state_text)
        if not code:
            continue
        # Governor cell is usually the 2nd or 3rd column. Try the first cell
        # whose text looks like a person's name (contains a space, not just numbers).
        governor_name: Optional[str] = None
        for c in cells[1:5]:
            txt = c.get_text(" ", strip=True).split("(")[0].strip()
            if txt and " " in txt and not any(ch.isdigit() for ch in txt):
                governor_name = txt
                break
        if governor_name:
            out[code] = {
                "name": governor_name,
                "accepted": _accepted_names(governor_name),
            }
    return out


def build_payload() -> Dict[str, Any]:
    api_key = _get_api_key()
    print(f"Fetching Congress members...", file=sys.stderr)
    congress = fetch_current_congress(api_key)
    print(f"Fetching governors...", file=sys.stderr)
    governors = fetch_governors()

    by_state: Dict[str, Any] = {}
    for code in US_STATES:
        entry: Dict[str, Any] = {}
        senators = congress.get(code, {}).get("senators", [])
        if senators:
            entry["senators"] = senators
        reps = congress.get(code, {}).get("reps_by_district", {})
        if reps:
            entry["reps_by_district"] = reps
        gov = governors.get(code)
        if gov:
            entry["governor"] = gov
        if entry:
            by_state[code] = entry

    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "schema_version": 1,
        "generated_at": now,
        "source": "auto-refresh",
        "federal": FEDERAL_OFFICIALS,
        "by_state": by_state,
    }


def main() -> int:
    payload = build_payload()

    # Sanity check: refuse to emit a payload that lost data catastrophically.
    state_count = len(payload.get("by_state", {}))
    if state_count < 40:
        print(
            f"ERROR: only {state_count} states with data — refusing to overwrite.",
            file=sys.stderr,
        )
        return 1

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote {OUTPUT_PATH} ({state_count} states)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
