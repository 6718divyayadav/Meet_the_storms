"""
donki_pipeline.py -- fetch CMEs from NASA DONKI and turn them into a clean table.

Main entry point:
    fetch_cme_table(start_date, end_date) -> pandas.DataFrame

Design choices (also documented in the README):
  * The /DONKI/CME endpoint already embeds every analysis of an event in the
    "cmeAnalyses" list, so one request gives both the event and its measurements.
  * One CME can have several analyses. We keep ONE per event:
        1. only analyses DONKI flags isMostAccurate=True are considered
           (if none is flagged, all analyses are considered);
        2. if several remain (DONKI sometimes flags more than one),
           we keep the one with the latest submissionTime.
  * Missing values are stored as NaN, never 0. Empty strings and sentinel
    values (-999 etc.) are converted to NaN. A speed or half-angle <= 0 is
    physically meaningless, so it is also treated as missing.
  * Raw API replies are cached in data/raw/ so re-running does not hit the
    rate limit again.
"""

import json
import os
import sqlite3
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import requests

BASE_URL = "https://api.nasa.gov/DONKI/CME"
RAW_DIR = Path("data/raw")
DB_PATH = Path("data/cme.db")

COLUMNS = [
    "event_id", "start_time_utc", "speed", "half_angle",
    "latitude", "longitude", "data_source",
]
EXTRA_COLUMNS = [
    "source_location", "measurement_technique", "n_analyses",
    "analysis_choice", "halo_keyword",
]
SENTINELS = {-999, -999.0, -9999, -9999.0, 999999}


# ----------------------------------------------------------------- API key
def get_api_key():
    """Read the key from NASA_API_KEY or a local .env file (never hard-code it)."""
    key = os.environ.get("NASA_API_KEY")
    if not key and Path(".env").exists():
        for line in Path(".env").read_text().splitlines():
            line = line.strip()
            if line.startswith("NASA_API_KEY="):
                key = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not key:
        print("WARNING: no NASA_API_KEY found, using DEMO_KEY (very low limits).")
        key = "DEMO_KEY"
    return key


# ---------------------------------------------------------------- fetching
def _to_date(d):
    if isinstance(d, datetime):
        return d.date()
    if isinstance(d, date):
        return d
    return datetime.strptime(str(d), "%Y-%m-%d").date()


def fetch_cme_raw(start_date, end_date, api_key=None, use_cache=True,
                  retries=4, pause=2.0):
    """Return the raw list of CME records for one window (YYYY-MM-DD)."""
    start, end = _to_date(start_date), _to_date(end_date)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    cache = RAW_DIR / f"cme_{start}_{end}.json"
    if use_cache and cache.exists():
        return json.loads(cache.read_text())

    api_key = api_key or get_api_key()
    params = {"startDate": str(start), "endDate": str(end), "api_key": api_key}

    for attempt in range(1, retries + 1):
        resp = requests.get(BASE_URL, params=params, timeout=60)
        if resp.status_code == 429:  # rate limited: wait and retry
            wait = pause * attempt * 5
            print(f"429 rate limit, waiting {wait:.0f}s (attempt {attempt}/{retries})")
            time.sleep(wait)
            continue
        if resp.status_code != 200:
            raise RuntimeError(f"DONKI returned HTTP {resp.status_code}: {resp.text[:200]}")
        if not resp.text.strip():  # DONKI returns an empty body when nothing is found
            records = []
        else:
            records = resp.json()
        if not isinstance(records, list):
            raise ValueError(f"Unexpected reply (not a list): {str(records)[:200]}")
        cache.write_text(json.dumps(records))
        return records
    raise RuntimeError("Gave up after repeated 429 (rate limit) responses.")


# ---------------------------------------------------------------- cleaning
def _num(value, positive_only=False):
    """Convert to float; None, '', sentinels (and <=0 if asked) become NaN."""
    if value is None or value == "":
        return np.nan
    try:
        x = float(value)
    except (TypeError, ValueError):
        return np.nan
    if x in SENTINELS or np.isnan(x):
        return np.nan
    if positive_only and x <= 0:
        return np.nan
    return x


def pick_analysis(analyses):
    """Choose ONE analysis per CME. Returns (analysis_or_None, label)."""
    if not analyses:
        return None, "no_analysis"
    flagged = [a for a in analyses if a.get("isMostAccurate")]
    pool, label = (flagged, "most_accurate") if flagged else (analyses, "none_flagged")
    if len(flagged) > 1:
        label = "most_accurate_tiebreak_latest"
    chosen = max(pool, key=lambda a: a.get("submissionTime") or "")
    return chosen, label


def flatten_record(rec):
    """Turn one nested DONKI CME record into one flat row (dict)."""
    analyses = rec.get("cmeAnalyses") or []
    a, label = pick_analysis(analyses)
    a = a or {}
    src = (rec.get("sourceLocation") or "").strip()
    notes = rec.get("generalNoteKeywords") or []
    return {
        "event_id": rec.get("activityID"),
        "start_time_utc": rec.get("startTime"),
        "speed": _num(a.get("speed"), positive_only=True),
        "half_angle": _num(a.get("halfAngle"), positive_only=True),
        "latitude": _num(a.get("latitude")),
        "longitude": _num(a.get("longitude")),
        "data_source": f"DONKI/{rec.get('catalog') or 'unknown'}",
        "source_location": src if src else np.nan,
        "measurement_technique": a.get("measurementTechnique") or np.nan,
        "n_analyses": len(analyses),
        "analysis_choice": label,
        "halo_keyword": "Halo CME" in notes,
        "_version": rec.get("versionId") or 0,
    }


def build_table(records):
    """List of raw records -> clean, de-duplicated DataFrame."""
    if not records:
        return pd.DataFrame(columns=COLUMNS + EXTRA_COLUMNS)
    df = pd.DataFrame([flatten_record(r) for r in records])
    # De-duplicate: the event ID is the primary key; keep the newest version.
    df = (df.sort_values("_version")
            .drop_duplicates("event_id", keep="last")
            .drop(columns="_version"))
    df["start_time_utc"] = pd.to_datetime(
        df["start_time_utc"], format="%Y-%m-%dT%H:%MZ", utc=True)
    df = df.sort_values("start_time_utc").reset_index(drop=True)
    return df[COLUMNS + EXTRA_COLUMNS]


def fetch_cme_table(start_date, end_date, chunk_days=30, api_key=None,
                    use_cache=True):
    """
    Reusable function: any date range in, one clean DataFrame out.
    The range is split into chunks of `chunk_days` so a single request never
    gets too large, then the chunks are joined and de-duplicated.
    """
    start, end = _to_date(start_date), _to_date(end_date)
    if end < start:
        raise ValueError("end_date is before start_date")
    all_records, cur = [], start
    while cur <= end:
        chunk_end = min(cur + timedelta(days=chunk_days - 1), end)
        all_records.extend(fetch_cme_raw(cur, chunk_end, api_key, use_cache))
        cur = chunk_end + timedelta(days=1)
    return build_table(all_records)


# ------------------------------------------------------------------ SQLite
def save_to_sqlite(df, db_path=DB_PATH):
    """Upsert rows keyed on event_id: re-running never creates duplicates."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    out = df.copy()
    out["start_time_utc"] = out["start_time_utc"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    out["halo_keyword"] = out["halo_keyword"].astype(int)
    out = out.astype(object).where(out.notna(), None)  # NaN -> NULL
    cols = list(out.columns)
    with sqlite3.connect(db_path) as con:
        con.execute(
            "CREATE TABLE IF NOT EXISTS cme ("
            "event_id TEXT PRIMARY KEY, start_time_utc TEXT, speed REAL, "
            "half_angle REAL, latitude REAL, longitude REAL, data_source TEXT, "
            "source_location TEXT, measurement_technique TEXT, "
            "n_analyses INTEGER, analysis_choice TEXT, halo_keyword INTEGER)")
        con.executemany(
            f"INSERT OR REPLACE INTO cme ({','.join(cols)}) "
            f"VALUES ({','.join('?' * len(cols))})",
            out.values.tolist())
        return con.execute("SELECT COUNT(*) FROM cme").fetchone()[0]


def load_from_sqlite(db_path=DB_PATH):
    with sqlite3.connect(db_path) as con:
        df = pd.read_sql_query("SELECT * FROM cme", con)
    df["start_time_utc"] = pd.to_datetime(df["start_time_utc"], utc=True)
    df["halo_keyword"] = df["halo_keyword"].astype(bool)
    return df.sort_values("start_time_utc").reset_index(drop=True)
