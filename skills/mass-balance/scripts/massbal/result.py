"""The results.json format: build, validate and write it.

Every run writes the same structure (schema SCHEMA_VERSION). Every key is always
present, with null or an empty list when there is nothing to report; times are
ISO 8601 with the data's UTC offset; there are no NaN or infinite numbers. The
`findings` list uses the same fields as the process-data-analytics skill, so one
reader handles both. The format is described in references/output_format.md.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from . import __version__

SCHEMA_VERSION = "1.1"
TOOL = "mass-balance"
REPORT = "mass_balance_report.html"     # the one file people open, at the top of the output folder
SUPPORT = "supporting_files"            # everything else

# Files a run writes, relative to the output folder. Old copies (also from the
# 1.0 layout, where everything sat at the top) are removed before a run, so the
# folder never mixes results from two runs.
_SUPPORT_NAMES = (
    "README.txt", "results.json", "mass_balance_report.md",
    "chart_closure.png", "chart_detection.png", "chart_volume_vs_mass.png",
    "constraint_residuals_hourly.csv", "detection.csv",
    "measured_variables_hourly.csv", "stream_mass_flows_daily.csv",
)
OUTPUT_FILES = (REPORT,) + tuple(f"{SUPPORT}/{n}" for n in _SUPPORT_NAMES)

TOP_KEYS = (
    "schema_version", "tool", "version", "plant", "inputs", "model", "summary",
    "takeaways", "actions", "engineer_notes", "findings",
    "data_quality", "envelopes", "constraints", "baseline", "baseline_closure", "volume_vs_mass",
    "reconciliation_baseline", "baseline_global_test", "detection", "incidents", "drift",
    "notes", "files",
)
FINDING_KEYS = (
    "id", "kind", "category", "unit", "start", "end", "hours", "severity", "tags", "summary",
    "statistic", "evidence", "context_changes", "checks", "plots",
)
INCIDENT_KEYS = (
    "id", "kind", "category", "severity", "start", "end", "onset_estimate", "peak_statistic",
    "verdict", "explained_by_verdict", "magnitude", "magnitude_units", "magnitude_text", "shape",
    "best_by_balance", "indistinguishable_by_balance", "alternatives", "ranking", "persisting",
    "ongoing_at_end_of_data", "hypothesis", "variable", "stream", "envelope", "equipment",
    "size_pct", "size_pct_of", "utility_tags_moved", "utility_tag_descriptions", "alternative_tags",
    "tags", "evidence", "checks",
)
DRIFT_KEYS = (
    "assessed", "significant", "statistic", "days", "explained_by_best", "slopes_per_day",
    "change_over_record", "ranking", "finding", "runner_up",
)
KINDS = ("meter_bias", "density_meter_bias", "density_relation_error", "analyzer_bias",
         "unmetered_loss", "calibration_drift")
CATEGORIES = ("Instrument error", "Material loss", "Unresolved", "Calibration drift")
SEVERITIES = ("strong", "moderate", "weak", None)


def iso(t) -> str | None:
    """ISO 8601 time, or None."""
    if t is None or (isinstance(t, float) and math.isnan(t)):
        return None
    ts = pd.Timestamp(t)
    return None if pd.isna(ts) else ts.isoformat()


def clean(o):
    """Plain JSON values: NaN and infinity become null, numpy and pandas types become Python."""
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, (pd.Timestamp, datetime, date)):
        return iso(o)
    if isinstance(o, np.ndarray):
        return [clean(v) for v in o.tolist()]
    if isinstance(o, (np.bool_, bool)):
        return bool(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return f if math.isfinite(f) else None
    if o is None or isinstance(o, (str, int)):
        return o
    return str(o)


def sha256(path) -> str | None:
    p = Path(path)
    if not p.is_file():
        return None
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def public_model(model: dict) -> dict:
    """The model as the user wrote it, without the keys the pipeline adds (leading underscore)."""
    if isinstance(model, dict):
        return {k: public_model(v) for k, v in model.items() if not str(k).startswith("_")}
    if isinstance(model, list):
        return [public_model(v) for v in model]
    return model


def normalise_drift(d) -> dict:
    out = {k: None for k in DRIFT_KEYS}
    out.update({"assessed": False, "significant": False, "slopes_per_day": {},
                "change_over_record": {}, "ranking": []})
    if d:
        out.update({k: v for k, v in d.items() if k in DRIFT_KEYS})
        out["assessed"] = True
        out["significant"] = bool(d.get("significant"))
    return out


def severity(peak, threshold) -> str | None:
    """How far beyond normal, not how dangerous."""
    if peak is None or not threshold:
        return None
    ratio = peak / threshold
    return "strong" if ratio >= 10 else "moderate" if ratio >= 3 else "weak"


def validate(result: dict) -> None:
    """Raise ValueError if the result does not match the format."""
    problems = []
    missing = [k for k in TOP_KEYS if k not in result]
    if missing:
        problems.append(f"missing top-level keys: {missing}")
    for f in result.get("findings", []):
        miss = [k for k in FINDING_KEYS if k not in f]
        if miss:
            problems.append(f"finding {f.get('id')} is missing {miss}")
        if f.get("kind") not in KINDS:
            problems.append(f"finding {f.get('id')} has unknown kind {f.get('kind')!r}")
        if f.get("category") not in CATEGORIES:
            problems.append(f"finding {f.get('id')} has unknown category {f.get('category')!r}")
        if f.get("severity") not in SEVERITIES:
            problems.append(f"finding {f.get('id')} has unknown severity {f.get('severity')!r}")
    for i in result.get("incidents", []):
        miss = [k for k in INCIDENT_KEYS if k not in i]
        if miss:
            problems.append(f"incident {i.get('id')} is missing {miss}")
    miss = [k for k in DRIFT_KEYS if k not in result.get("drift", {})]
    if miss:
        problems.append(f"drift is missing {miss}")
    for key in ("takeaways", "actions", "engineer_notes"):
        v = result.get(key)
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
            problems.append(f"{key} must be a list of non-empty strings")
    if not result.get("takeaways"):
        problems.append("takeaways is empty")
    ids = [f.get("id") for f in result.get("findings", [])]
    if len(ids) != len(set(ids)):
        problems.append("finding ids are not unique")
    try:
        json.dumps(result, allow_nan=False)
    except (TypeError, ValueError) as e:
        problems.append(f"not plain JSON: {e}")
    if problems:
        raise ValueError("results.json does not match schema " + SCHEMA_VERSION + ":\n  " + "\n  ".join(problems))


def clear_outputs(out: Path) -> None:
    for name in OUTPUT_FILES + _SUPPORT_NAMES:
        f = out / name
        if f.is_file():
            f.unlink()


README_TXT = """Supporting files for the mass balance report
=============================================

Open ../mass_balance_report.html for the results. These files are for anyone
who wants the numbers behind it, in Excel or in their own tools.

results.json                      Everything in the report, machine-readable (format: references/output_format.md in the skill)
mass_balance_report.md            The report as Markdown
chart_closure.png                 Each balance over time, with incidents shaded
chart_detection.png               The detection statistic against its alarm threshold
chart_volume_vs_mass.png          Volume against mass basis (only when volumetric meters are involved)
constraint_residuals_hourly.csv   Each balance's residual, hourly
measured_variables_hourly.csv     Every measured value used in the balance, hourly
stream_mass_flows_daily.csv       Each stream in kg/h, daily averages
detection.csv                     Hourly detection statistics
"""


def write(result: dict, out: Path) -> Path:
    """Validate, list the files written, and write results.json (keys in the fixed order)."""
    out = Path(out)
    sup = out / SUPPORT
    sup.mkdir(parents=True, exist_ok=True)
    (sup / "README.txt").write_text(README_TXT, encoding="utf-8")
    result.setdefault("engineer_notes", [])
    result["files"] = sorted({n for n in OUTPUT_FILES if (out / n).is_file()} | {f"{SUPPORT}/results.json"})
    result = {k: result[k] for k in TOP_KEYS if k in result} | {k: v for k, v in result.items() if k not in TOP_KEYS}
    result = clean(result)
    validate(result)
    p = sup / "results.json"
    p.write_text(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    return p


def read(out: Path) -> dict:
    return json.loads((Path(out) / SUPPORT / "results.json").read_text(encoding="utf-8"))


def header(model: dict, history, tags, model_path, *, history_source: str | None = None) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": TOOL,
        "version": __version__,
        "plant": model.get("plant"),
        # Record input paths as supplied and checksum the files actually used.
        "inputs": {
            "history": model["data"]["history"] if history_source is None else history_source,
            "history_sha256": sha256(history),
            "tags": model["data"]["tags"], "tags_sha256": sha256(tags),
            "model": Path(model_path).name if model_path else None,
            "model_sha256": sha256(model_path) if model_path else None,
        },
        "model": public_model(model),
    }
