"""
catalogue_app.py -- searchable CME catalogue (Days 5-6).

Run with:   streamlit run catalogue_app.py

Features
  * search by date range or event ID
  * filter by speed, angular width and halo status
  * detail view of one event, with a clear list of missing fields
  * "Adopted storm" button that opens the adopted storm's full record
  * optional data refresh (fetches a date range and upserts it into SQLite)
"""

import datetime as dt

import numpy as np
import pandas as pd
import streamlit as st

from catalogue_lib import (HALO_CLASSES, HALO_MIN_WIDTH, KEY_FIELDS,
                           PARTIAL_HALO_MIN_WIDTH, filter_events,
                           load_catalogue, missing_fields, sanity_check)

ADOPTED_ID = "2024-05-09T09:24:00-CME-001"

st.set_page_config(page_title="CME Catalogue", page_icon="☀️", layout="wide")


@st.cache_data(show_spinner="Loading catalogue...")
def get_data():
    return load_catalogue()


st.title("☀️ CME Catalogue")
st.caption("Source: NASA DONKI (CME + CME analyses). Missing values are shown "
           "as empty, never as 0.")

df, source = get_data()

# ------------------------------------------------------------- data refresh
with st.expander("Refresh data from NASA DONKI"):
    st.write("Fetches the range below (30-day chunks, cached on disk) and adds "
             "new events to data/cme.db. Re-running never creates duplicates.")
    c1, c2 = st.columns(2)
    r_start = c1.date_input("From", dt.date(2024, 5, 1), key="r_start")
    r_end = c2.date_input("To", dt.date(2024, 5, 31), key="r_end")
    if st.button("Fetch and update database"):
        from donki_pipeline import fetch_cme_table, save_to_sqlite
        with st.spinner("Contacting NASA..."):
            try:
                new = fetch_cme_table(r_start, r_end)
                total = save_to_sqlite(new)
                st.success(f"Fetched {len(new)} events; database now holds {total}.")
                st.cache_data.clear()
                st.rerun()
            except Exception as exc:  # show the reason instead of a traceback
                st.error(f"Fetch failed: {exc}")

if df is None:
    st.warning(source)
    st.stop()

st.sidebar.success(f"{len(df):,} events loaded\n\n{source}")

# ----------------------------------------------------------------- filters
st.sidebar.header("Filters")
tmin = df["start_time_utc"].min().date()
tmax = df["start_time_utc"].max().date()
dates = st.sidebar.date_input("Date range (UTC)", (tmin, tmax),
                              min_value=tmin, max_value=tmax)
start, end = (dates if isinstance(dates, tuple) and len(dates) == 2
              else (tmin, tmax))

query = st.sidebar.text_input("Event ID contains", "",
                              placeholder="e.g. 2024-05-09")

smax = float(np.nanmax(df["speed"])) if df["speed"].notna().any() else 3500.0
speed_range = st.sidebar.slider("Speed (km/s)", 0.0, float(np.ceil(smax)),
                                (0.0, float(np.ceil(smax))), step=10.0)

wmax = float(np.nanmax(df["width"])) if df["width"].notna().any() else 360.0
width_range = st.sidebar.slider("Angular width (deg)", 0.0, float(np.ceil(wmax)),
                                (0.0, float(np.ceil(wmax))), step=5.0)

halo = st.sidebar.multiselect("Halo status", HALO_CLASSES, default=HALO_CLASSES)
st.sidebar.caption(f"Rule: width = 2 x half-angle. Halo: width >= "
                   f"{HALO_MIN_WIDTH:.0f} deg. Partial halo: width > "
                   f"{PARTIAL_HALO_MIN_WIDTH:.0f} deg. Unknown: half-angle missing.")

keep_missing = st.sidebar.checkbox(
    "Keep events whose speed/width is missing", value=True,
    help="Missing values cannot be compared with a slider. Untick to drop "
         "them whenever a speed or width slider is narrowed.")

# Only apply a slider if the user moved it, so untouched sliders never drop events.
full_speed = (0.0, float(np.ceil(smax)))
full_width = (0.0, float(np.ceil(wmax)))
view = filter_events(
    df, start=start, end=end, event_query=query,
    speed_range=None if speed_range == full_speed else speed_range,
    width_range=None if width_range == full_width else width_range,
    halo=halo, keep_missing=keep_missing)

# ------------------------------------------------------------------ results
st.subheader(f"{len(view):,} matching events")
m1, m2, m3, m4 = st.columns(4)
m1.metric("Events", f"{len(view):,}")
m2.metric("Median speed", f"{view['speed'].median():.0f} km/s"
          if view["speed"].notna().any() else "n/a")
m3.metric("Halo + partial halo",
          f"{view['halo_class'].isin(['halo', 'partial halo']).mean() * 100:.1f}%"
          if len(view) else "n/a")
m4.metric("Mean completeness",
          f"{view['completeness'].mean() * 100:.0f}%" if len(view) else "n/a")

show_cols = ["event_id", "start_time_utc", "speed", "width", "halo_class",
             "latitude", "longitude", "source_location", "completeness"]
st.dataframe(view[show_cols], use_container_width=True, hide_index=True,
             height=320,
             column_config={"completeness": st.column_config.ProgressColumn(
                 "completeness", min_value=0.0, max_value=1.0, format="%.2f")})
st.download_button("Download these rows as CSV",
                   view.to_csv(index=False).encode(), "cme_selection.csv")

# ------------------------------------------------------------- event detail
st.subheader("Event detail")
ids = view["event_id"].tolist()
if st.button(f"Jump to adopted storm ({ADOPTED_ID})"):
    st.session_state["pick_id"] = ADOPTED_ID

pick = st.session_state.get("pick_id")
if pick and pick not in ids:
    # The adopted storm may be hidden by the filters: show it anyway.
    ids = [pick] + ids
choice = st.selectbox("Choose an event", ids,
                      index=ids.index(pick) if pick in ids else 0) if ids else None

if choice:
    st.session_state["pick_id"] = choice
    hit = df[df["event_id"] == choice]
    if hit.empty:
        st.error(f"{choice} is not in the loaded data. Fetch its month with the "
                 "refresh box above.")
    else:
        row = hit.iloc[0]
        left, right = st.columns([2, 1])
        with left:
            st.markdown(f"**{row['event_id']}**  \nStart (UTC): "
                        f"`{row['start_time_utc']}`  \nSource: `{row['data_source']}`")
            st.table(row.astype(str).replace({"nan": "(missing)", "NaT": "(missing)",
                                              "None": "(missing)"})
                     .rename("value").to_frame())
        with right:
            st.metric("Completeness", f"{row['completeness'] * 100:.0f}%")
            miss = missing_fields(row)
            if miss:
                st.warning("Missing fields: " + ", ".join(miss))
            else:
                st.success("No key field is missing.")
            for note in sanity_check(row):
                st.info(note)
            if row["analysis_choice"] == "no_analysis":
                st.caption("DONKI holds no analysis for this event, so speed, "
                           "angle and position are unavailable.")
else:
    st.info("No events match the current filters.")
