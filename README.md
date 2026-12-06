# Chasing Solar Storms: CME Tracking & Forecasting (Module 2, Days 3-4)

Pipeline that fetches CME records from NASA DONKI and builds a clean pandas table.

## Adopted storm
- **Event ID:** `2024-05-09T09:24:00-CME-001`  <!-- replace with your assigned storm -->
- **Date:** 2024-05-09 (first seen in SOHO LASCO C2)

## Files
| File | Purpose |
|---|---|
| `donki_pipeline.py` | Reusable code: `fetch_cme_table(start_date, end_date)` returns a DataFrame |
| `day3_4_pipeline.ipynb` | Step-by-step notebook (Core, Enhanced, Advanced) |
| `data/cme_2024-05.csv` | Clean table for May 2024 (created by the notebook) |

## How to run
1. Python 3.9+ and `pip install -r requirements.txt`
2. Get a free key at https://api.nasa.gov
3. Copy `.env.example` to `.env` and paste your key (`.env` is in `.gitignore`; never commit it), or set `NASA_API_KEY` in your environment.
4. `jupyter notebook day3_4_pipeline.ipynb`, then Run All.

## Method and decisions
- **One request, two record types:** `/DONKI/CME` already embeds the analyses (`cmeAnalyses`), so speed, half-angle, latitude and longitude come from the same reply.
- **Several analyses per CME:** keep those flagged `isMostAccurate`; DONKI sometimes flags more than one, so the tie-break is the latest `submissionTime`. The choice is stored in `analysis_choice`.
- **Missing data:** stored as NaN, never 0. Empty strings, sentinel values (-999) and speed/half-angle <= 0 become NaN.
- **Time:** `startTime` converted to timezone-aware UTC datetimes.
- **Duplicates:** `event_id` (the `activityID`) is the primary key; only the newest version is kept.
- **Rate limits:** HTTP status is checked, 429 is retried with a wait, replies are cached in `data/raw/`.
- **Enhanced:** any date range, fetched in 30-day chunks and joined.
- **Advanced:** SQLite upsert on `event_id`, so re-running never creates duplicate rows.
