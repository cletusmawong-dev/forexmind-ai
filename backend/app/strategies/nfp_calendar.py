"""
FOREXMIND FINAL PACKAGE 2026-11-17  |  READY TO IMPLEMENT  |  helper module
USED BY: gold_asia_range_bo.py (GARB-N) and gold_ny_trendday_orb_trail.py (GTD-T-N) - both SKIP the NFP release day (UTC calendar date of the entry)
API: is_nfp_day(ts), nfp_mask(index), nfp_dates(start, end), nfp_date_set()
DATA: nfp_dates.json (132 dates, 2016-01 to 2026-12) is loaded first; the rule below fills every later month (to 2028-12)
CHECKED: the rule reproduces the published BLS schedule for Nov 2026 to Dec 2027 (14 of 14 dates) on 2026-11-17. Next releases: 2026-12-04, 2027-01-08, 2027-02-05
ACTION: each month confirm the BLS date at bls.gov/schedule/news_release/empsit.htm; if a release is postponed, skip the real day
PLACEMENT: copy next to the strategy files (it also finds ../calendars/nfp_dates.json)
------------------------------------------------------------------------------
US Non-Farm Payrolls (BLS Employment Situation) calendar used in round-11 research.

THIS IS A RULE-DERIVED SCHEDULE, not a scrape of official BLS release dates.
Rule (reproduces news/nfp_dates.json 2016-01 → 2026-12 exactly, 132/132):
  1. Take the Sunday–Saturday week that contains the 12th of the PREVIOUS month
     (the CES "reference week").
  2. Take that week's Friday, then add three weeks.
  3. If that Friday is New Year's Day, use the following Friday.

This is NOT a simple "first Friday of the month" calendar: 14 of 132 dates in
2016–2026 differ, always when the first Friday falls on the 1st–3rd of the month.

The schedule is approximate in government-shutdown months (and any other BLS delay).
The live agent MUST still check the official BLS calendar each month and, if a
release is postponed, skip the actual release day (and not the rule-derived day).

Source list: ../calendars/nfp_dates.json (copy of prop/round11/news/nfp_dates.json).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Set

import pandas as pd

_HERE = Path(__file__).resolve().parent
_JSON_CANDIDATES = [
    _HERE.parent / "calendars" / "nfp_dates.json",
    _HERE / "nfp_dates.json",
    Path("/workspace/trading/prop/round11/news/nfp_dates.json"),
]


def generate_nfp_dates(start: str = "2016-01-01", end: str = "2028-12-31") -> pd.DatetimeIndex:
    """Friday 3 weeks after the reference-week Friday, NYD rolled to the next Friday."""
    out = []
    for p in pd.period_range(start, end, freq="M"):
        y, m = int(p.year), int(p.month)
        py, pm = (y - 1, 12) if m == 1 else (y, m - 1)
        twelfth = pd.Timestamp(py, pm, 12)
        week_sunday = twelfth - pd.Timedelta(days=(int(twelfth.dayofweek) + 1) % 7)
        ref_friday = week_sunday + pd.Timedelta(days=5)
        rel = ref_friday + pd.Timedelta(days=21)
        if rel.month == 1 and rel.day == 1:
            rel = rel + pd.Timedelta(days=7)
        out.append(rel.normalize())
    return pd.DatetimeIndex(out)


def _load_json() -> pd.DatetimeIndex | None:
    for p in _JSON_CANDIDATES:
        if p.is_file():
            vals = json.loads(p.read_text())
            return pd.to_datetime(vals)
    return None


def nfp_dates(start: str = "2016-01-01", end: str = "2028-12-31") -> pd.DatetimeIndex:
    """Prefer the shipped research JSON inside the requested window; fill gaps with the rule."""
    gen = generate_nfp_dates(start, end)
    js = _load_json()
    if js is None:
        return gen
    js = js.normalize()
    lo, hi = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    js = js[(js >= lo) & (js <= hi)]
    # union: research dates win where they exist; rule covers future months
    extra = gen[~gen.isin(js)]
    return js.append(extra).sort_values()


_DATE_SET: Set[object] | None = None


def nfp_date_set() -> Set[object]:
    global _DATE_SET
    if _DATE_SET is None:
        _DATE_SET = set(nfp_dates().date)
    return _DATE_SET


def is_nfp_day(ts) -> bool:
    """True if the UTC calendar date of ts is a rule-derived NFP release day."""
    t = pd.Timestamp(ts)
    if t.tzinfo is not None:
        t = t.tz_convert("UTC").tz_localize(None)
    return t.normalize().date() in nfp_date_set()


def nfp_mask(index: Iterable) -> pd.Series:
    """Boolean Series aligned to a DatetimeIndex: True on NFP calendar dates (UTC)."""
    ix = pd.DatetimeIndex(index)
    if ix.tz is not None:
        days = ix.tz_convert("UTC").tz_localize(None).normalize()
    else:
        days = ix.normalize()
    s = nfp_date_set()
    return pd.Series([d.date() in s for d in days], index=ix)
