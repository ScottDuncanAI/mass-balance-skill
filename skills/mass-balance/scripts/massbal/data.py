"""Load historian exports and tag dictionaries.

Historian data comes in two shapes and the loader accepts both:

* **long**: one row per stored sample, columns like ``tag, timestamp, value[, quality]``.
  Typical of a compressed historian export (swinging door, exception reporting):
  timestamps are irregular and differ from tag to tag.
* **wide**: one row per timestamp, one column per tag. Typical of an interpolated
  export or a spreadsheet.

Everything is returned as a wide frame on a regular grid. Compressed data is
interpolated linearly between stored points, which is the correct reconstruction
for swinging-door compression. Samples flagged BAD break the interpolation so
nothing is invented across an outage.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

__all__ = ["TagInfo", "load_tags", "load_history", "history_tags", "HistoryInfo", "flag_frozen"]

_TAG_COLS = ("tag", "name", "tagname", "tag_name", "point", "pointname")
_TIME_COLS = ("timestamp", "time", "datetime", "date_time", "ts", "date")
_VALUE_COLS = ("value", "val", "pv", "reading")
_QUALITY_COLS = ("quality", "status", "q", "qual")
_BAD_WORDS = {"bad", "b", "invalid", "error", "comm fail", "no data", "2"}


@dataclass
class TagInfo:
    tag: str
    description: str = ""
    units: str = ""
    lo: float | None = None
    hi: float | None = None
    area: str = ""
    loop: str = ""
    role: str = ""
    extra: dict = field(default_factory=dict)


def _pick(cols, options):
    low = {c.lower().strip(): c for c in cols}
    for o in options:
        if o in low:
            return low[o]
    return None


def load_tags(path: str | Path) -> dict[str, TagInfo]:
    """Read a tag dictionary (CSV or Excel). Column names are matched loosely."""
    path = Path(path)
    df = pd.read_excel(path) if path.suffix.lower() in (".xlsx", ".xls") else pd.read_csv(path)
    cols = list(df.columns)
    c_tag = _pick(cols, _TAG_COLS)
    if c_tag is None:
        raise ValueError(f"{path}: no tag column (looked for {_TAG_COLS})")
    c_desc = _pick(cols, ("description", "desc", "descriptor", "service"))
    c_units = _pick(cols, ("units", "eng_units", "engunits", "uom", "unit_of_measure", "eu"))
    c_lo = _pick(cols, ("range_lo", "lo", "low", "zero", "min", "eu_lo", "range_low"))
    c_hi = _pick(cols, ("range_hi", "hi", "high", "span", "max", "eu_hi", "range_high"))
    c_area = _pick(cols, ("unit", "area", "plant_unit", "equipment", "system"))
    c_loop = _pick(cols, ("loop", "control_loop"))
    c_role = _pick(cols, ("role", "type", "point_type"))
    out: dict[str, TagInfo] = {}
    for _, r in df.iterrows():
        tag = str(r[c_tag]).strip()
        if not tag or tag.lower() == "nan":
            continue

        def g(c):
            if c is None:
                return ""
            v = r[c]
            return "" if pd.isna(v) else str(v).strip()

        def f(c):
            try:
                return float(r[c]) if c is not None and not pd.isna(r[c]) else None
            except (TypeError, ValueError):
                return None

        used = {c_tag, c_desc, c_units, c_lo, c_hi, c_area, c_loop, c_role}
        out[tag] = TagInfo(tag=tag, description=g(c_desc), units=g(c_units), lo=f(c_lo), hi=f(c_hi),
                           area=g(c_area), loop=g(c_loop), role=g(c_role),
                           extra={c: r[c] for c in cols if c not in used})
    return out


@dataclass
class HistoryInfo:
    shape: str
    n_tags: int
    start: pd.Timestamp
    end: pd.Timestamp
    grid: str
    bad_fraction: dict[str, float]
    source: str


def _read_any(path: Path) -> pd.DataFrame:
    suf = path.suffix.lower()
    if suf == ".parquet":
        return pd.read_parquet(path)
    if suf in (".xlsx", ".xls"):
        return pd.read_excel(path)
    return pd.read_csv(path)


def history_tags(path: str | Path) -> set[str]:
    """List every tag without loading measurement values."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".parquet":
        import pyarrow.parquet as pq

        columns = pq.read_schema(path).empty_table().to_pandas().columns
    else:
        read = pd.read_excel if suffix in (".xlsx", ".xls") else pd.read_csv
        columns = read(path, nrows=0).columns

    tag = _pick(columns, _TAG_COLS)
    if tag is None:
        return set(columns) - {_pick(columns, _TIME_COLS)}
    if suffix == ".parquet":
        values = pd.read_parquet(path, columns=[tag])
    else:
        values = read(path, usecols=[tag])
    return set(values[tag].astype(str).unique())


def _is_bad(q) -> np.ndarray:
    s = pd.Series(q)
    if pd.api.types.is_numeric_dtype(s):
        return (s.to_numpy() >= 2)
    return s.astype(str).str.strip().str.lower().isin(_BAD_WORDS).to_numpy()


def load_history(path: str | Path, tags: list[str] | None = None, grid: str = "1min",
                 start=None, end=None, max_gap: str = "30min") -> tuple[pd.DataFrame, HistoryInfo]:
    """Load historian data as a wide frame on a regular grid.

    ``tags`` limits what is loaded. ``max_gap`` is the longest stretch between stored
    samples that is still interpolated; longer gaps stay empty.
    """
    path = Path(path)
    df = _read_any(path)
    cols = list(df.columns)
    c_tag = _pick(cols, _TAG_COLS)
    c_time = _pick(cols, _TIME_COLS)
    if c_time is None:
        if isinstance(df.index, pd.DatetimeIndex):
            df = df.reset_index()
            cols = list(df.columns)
            c_time = cols[0]
        else:
            raise ValueError(f"{path}: no timestamp column (looked for {_TIME_COLS})")
    df[c_time] = pd.to_datetime(df[c_time])
    if start is not None:
        df = df[df[c_time] >= pd.Timestamp(start)]
    if end is not None:
        df = df[df[c_time] <= pd.Timestamp(end)]
    t0, t1 = df[c_time].min(), df[c_time].max()
    index = pd.date_range(t0.floor(grid), t1.ceil(grid), freq=grid)
    bad_frac: dict[str, float] = {}

    if c_tag is not None:
        shape = "long"
        c_val = _pick(cols, _VALUE_COLS) or [c for c in cols if c not in (c_tag, c_time)][0]
        c_q = _pick(cols, _QUALITY_COLS)
        df[c_tag] = df[c_tag].astype(str)
        if tags is not None:
            df = df[df[c_tag].isin(set(tags))]
        series = {}
        gap = pd.Timedelta(max_gap)
        for tag, g in df.groupby(c_tag, observed=True):
            g = g.sort_values(c_time)
            t = pd.DatetimeIndex(g[c_time]).asi8
            v = pd.to_numeric(g[c_val], errors="coerce").to_numpy(dtype=float)
            bad = _is_bad(g[c_q]) if c_q is not None else np.zeros(len(g), bool)
            bad |= ~np.isfinite(v)
            bad_frac[tag] = float(bad.mean()) if len(bad) else 0.0
            series[tag] = _reconstruct(t, v, bad, index, gap)
        wide = pd.DataFrame(series, index=index)
    else:
        shape = "wide"
        df = df.set_index(c_time).sort_index()
        keep = [c for c in df.columns if tags is None or c in set(tags)]
        df = df[keep].apply(pd.to_numeric, errors="coerce")
        for c in keep:
            bad_frac[c] = float(df[c].isna().mean())
        wide = df.resample(grid).mean().reindex(index)
    info = HistoryInfo(shape=shape, n_tags=wide.shape[1], start=index[0], end=index[-1], grid=grid,
                       bad_fraction=bad_frac, source=str(path))
    return wide, info


def _reconstruct(t, v, bad, index, gap) -> np.ndarray:
    """Linear interpolation of stored samples onto the grid, never across BAD or long gaps."""
    good = ~bad
    if good.sum() < 2:
        return np.full(len(index), np.nan)
    tg, vg = t[good], v[good]
    tg_i = np.asarray(tg, dtype=np.int64)
    xi_i = index.asi8
    out = np.interp(xi_i, tg_i, vg, left=np.nan, right=np.nan)
    # Grid points whose bracketing good samples are too far apart, or which sit
    # after a BAD sample before the next good one, are not reconstructable.
    k = np.searchsorted(tg_i, xi_i, side="right")
    k = np.clip(k, 1, len(tg_i) - 1)
    span = tg_i[k] - tg_i[k - 1]
    out[span > gap.value] = np.nan
    if bad.any():
        t_all = np.asarray(t, dtype=np.int64)
        kb = np.searchsorted(t_all, xi_i, side="right") - 1
        valid = kb >= 0
        last_is_bad = np.zeros(len(xi_i), bool)
        last_is_bad[valid] = bad[kb[valid]]
        out[last_is_bad] = np.nan
    return out


def flag_frozen(wide: pd.DataFrame, min_hours: float = 4.0, exclude: set[str] | None = None) -> dict[str, list]:
    """Stretches where an analog tag does not change at all for ``min_hours`` or more.

    A frozen transmitter usually reports good quality, so this is the only way to
    catch it. Setpoints, modes and other discrete tags are excluded by the caller.
    """
    out: dict[str, list] = {}
    step = (wide.index[1] - wide.index[0]) if len(wide.index) > 1 else pd.Timedelta("1min")
    n_min = int(pd.Timedelta(hours=min_hours) / step)
    for c in wide.columns:
        if exclude and c in exclude:
            continue
        s = wide[c]
        same = s.diff().abs() < 1e-12
        run_id = (~same).cumsum()
        runs = same.groupby(run_id).sum()
        long_runs = runs[runs >= n_min]
        spans = []
        for rid in long_runs.index:
            idx = s.index[run_id == rid]
            spans.append((idx[0], idx[-1]))
        if spans:
            out[c] = spans
    return out
