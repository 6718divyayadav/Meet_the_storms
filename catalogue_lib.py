"""
catalogue_lib.py -- search, filter and describe the CME table.

Used by catalogue_app.py (Streamlit) and by data_quality_audit.ipynb, so the
halo rule and the completeness score are defined in exactly one place.

HALO RULE (definitions vary between catalogues, so it is stated here):
    width = 2 * half_angle                      (degrees)
    "halo"          : width >= HALO_MIN_WIDTH   (350 deg, i.e. ~full ring)
    "partial halo"  : PARTIAL_HALO_MIN_WIDTH < width < HALO_MIN_WIDTH   (> 120 deg)
    "not halo"      : width <= PARTIAL_HALO_MIN_WIDTH
    "unknown"       : half_angle is missing (width cannot be computed)
The 120 deg cut-off follows the CDAW convention for partial halos.
"""

from pathlib import Path

import numpy as np
import pandas as pd

HALO_MIN_WIDTH = 350.0
PARTIAL_HALO_MIN_WIDTH = 120.0

# Fields used for the completeness score and the "missing fields" list.
# "direction" = latitude and longitude (DONKI has no central position angle).
KEY_FIELDS = ["speed", "half_angle", "latitude", "longitude", "source_location"]

HALO_CLASSES = ["halo", "partial halo", "not halo", "unknown"]


# ------------------------------------------------------------------ loading
def load_catalogue(db_path="data/cme.db", csv_glob="data/cme_*.csv"):
    """
    Load the table from the SQLite database if it exists, otherwise from the
    CSV files in data/. Returns (DataFrame, description_of_source) or
    (None, message) if nothing is found.
    """
    db_path = Path(db_path)
    if db_path.exists():
        from donki_pipeline import load_from_sqlite
        df = load_from_sqlite(db_path)
        if len(df):
            return add_derived(df), f"SQLite database {db_path}"
    files = sorted(Path(".").glob(csv_glob))
    if files:
        parts = [pd.read_csv(f) for f in files]
        df = pd.concat(parts, ignore_index=True).drop_duplicates("event_id", keep="last")
        df["start_time_utc"] = pd.to_datetime(df["start_time_utc"], utc=True)
        if "halo_keyword" in df.columns:
            df["halo_keyword"] = df["halo_keyword"].astype(bool)
        df = df.sort_values("start_time_utc").reset_index(drop=True)
        return add_derived(df), f"{len(files)} CSV file(s) in data/"
    return None, "No data found. Run day3_4_pipeline.ipynb first (it writes data/*.csv)."


# --------------------------------------------------------------- derived cols
def halo_class(width):
    if pd.isna(width):
        return "unknown"
    if width >= HALO_MIN_WIDTH:
        return "halo"
    if width > PARTIAL_HALO_MIN_WIDTH:
        return "partial halo"
    return "not halo"


def add_derived(df):
    """Add width, halo_class, completeness (0-1) and n_missing."""
    out = df.copy()
    out["width"] = 2.0 * out["half_angle"]
    out["halo_class"] = out["width"].map(halo_class)
    present = out[KEY_FIELDS].notna()
    out["completeness"] = present.mean(axis=1)
    out["n_missing"] = (~present).sum(axis=1)
    return out


def missing_fields(row):
    """List the key fields that are missing for one event (a row or a dict)."""
    return [f for f in KEY_FIELDS if pd.isna(row.get(f))]


# ----------------------------------------------------------------- filtering
def _in_range(series, lo, hi, keep_missing):
    ok = series.between(lo, hi)
    return ok | series.isna() if keep_missing else ok


def filter_events(df, start=None, end=None, event_query="",
                  speed_range=None, width_range=None, halo=None,
                  keep_missing=True):
    """
    Return the rows matching every filter that is given.

    start, end    : dates (inclusive), compared in UTC
    event_query   : text that must appear in event_id (case-insensitive)
    speed_range   : (min, max) km/s
    width_range   : (min, max) degrees
    halo          : list of halo classes to keep, e.g. ["halo", "partial halo"]
    keep_missing  : if True, events whose speed/width is missing are NOT dropped
                    by the speed/width filters (they cannot be judged either
                    way). If False they are dropped. Show this choice to users.
    """
    m = pd.Series(True, index=df.index)
    if start is not None:
        m &= df["start_time_utc"] >= pd.Timestamp(start, tz="UTC")
    if end is not None:
        m &= df["start_time_utc"] < pd.Timestamp(end, tz="UTC") + pd.Timedelta(days=1)
    if event_query:
        m &= df["event_id"].str.contains(event_query.strip(), case=False, regex=False)
    if speed_range is not None:
        m &= _in_range(df["speed"], *speed_range, keep_missing)
    if width_range is not None:
        m &= _in_range(df["width"], *width_range, keep_missing)
    if halo is not None:
        m &= df["halo_class"].isin(halo)
    return df[m]


def sanity_check(row):
    """Plain-language checks for one event (used for the adopted storm)."""
    notes = []
    s = row.get("speed")
    if pd.isna(s):
        notes.append("Speed is missing.")
    elif 100 <= s <= 3500:
        notes.append(f"Speed {s:.0f} km/s is in the realistic CME range (about 100-3500 km/s).")
    else:
        notes.append(f"Speed {s:.0f} km/s is outside the usual 100-3500 km/s range: check it.")
    lat, lon = row.get("latitude"), row.get("longitude")
    if pd.notna(lat) and not -90 <= lat <= 90:
        notes.append("Latitude is outside -90..90: check it.")
    if pd.notna(lon) and not -180 <= lon <= 180:
        notes.append("Longitude is outside -180..180: check it.")
    w = row.get("width")
    if pd.notna(w) and not 0 < w <= 360:
        notes.append("Width is outside 0..360 degrees: check it.")
    return notes
