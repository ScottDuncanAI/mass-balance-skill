"""Run a complete mass balance from a checked model and write the results."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from . import result as fmt
from .data import flag_frozen, load_history, load_tags
from .diagnose import detect, drift, utility_evidence, valve_evidence
from .engine import FREE_SIGMA, build_problem
from .model import check_model
from .takeaways import build as build_takeaways
from .reconcile import hypotheses, residual_series

__all__ = ["run"]


def _stream_envelope(sid, model):
    for e in model["envelopes"]:
        res = e.get("_resolved", {})
        if sid in res.get("in", []) + res.get("out", []):
            return e["id"]
    return None


def _describe(h, model) -> dict:
    """Kind, tags, envelope and field checks for one hypothesis."""
    smodel = {s["id"]: s for s in model["streams"]}
    if h.kind == "loss":
        e = next((x for x in model["envelopes"] if x["id"] == h.envelope), {})
        equip = ", ".join(e.get("equipment", [])) or h.envelope
        checks = [f"Walk down {equip}: drains, vents, sample points, seals and relief valves."]
        if e.get("watch_tags"):
            checks.append(f"Check the utility-side measurements ({', '.join(e['watch_tags'])}) for process "
                          "material, and take a sample of the utility return.")
        return {"kind": "unmetered_loss", "tags": [], "unit": h.envelope, "checks": checks}
    sid, _, rest = h.variable.partition(".")
    s = smodel.get(sid, {})
    name = s.get("name", sid)
    unit = _stream_envelope(sid, model)
    if rest == "flow":
        tag = (s.get("flow") or {}).get("tag", h.variable)
        valves = [v.get("position_tag") for v in s.get("valves", []) if v.get("position_tag")]
        checks = [f"Check {tag} ({name}) against its last calibration, a clamp-on meter or a tank gauge."]
        if valves:
            checks.append(f"Trend {tag} against its valve position ({', '.join(valves)}) over the incident.")
        return {"kind": "meter_bias", "tags": [tag] + valves, "unit": unit, "checks": checks}
    if rest == "rho":
        spec = s.get("density") or {}
        dtag = (spec.get("tag") if isinstance(spec, dict) else None) or (s.get("density_reading") or {}).get("tag")
        if dtag:
            return {"kind": "density_meter_bias", "tags": [dtag], "unit": unit,
                    "checks": [f"Compare {dtag} ({name}) with a lab density on a sample taken at the same time."]}
        ttag = (s.get("temperature") or {}).get("tag")
        return {"kind": "density_relation_error", "tags": [ttag] if ttag else [], "unit": unit,
                "checks": [f"Check the density relation used for {name}, its composition inputs"
                           + (f" and the temperature from {ttag}." if ttag else ".")]}
    if rest.startswith("w."):
        comp = rest[2:]
        tag = ((s.get("composition") or {}).get(comp) or {}).get("tag", comp)
        return {"kind": "analyzer_bias", "tags": [tag], "unit": unit,
                "checks": [f"Take a lab sample at {tag} ({comp} in {name}) and compare it with the analyzer reading."]}
    return {"kind": "meter_bias", "tags": [], "unit": unit, "checks": [f"Check {h.label}."]}


def _fmt_time(t) -> str:
    return pd.Timestamp(t).strftime("%b %d at %H:%M").replace(" 0", " ")


def _model_tags(model) -> set[str]:
    out = set()

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in ("tag", "position_tag") and isinstance(v, str):
                    out.add(v)
                elif k == "watch_tags" and isinstance(v, list):
                    out.update(v)
                else:
                    walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk({k: v for k, v in model.items() if k not in ("notes",)})
    return out


def _finding(h, b, model) -> str:
    """One plain sentence for a hypothesis and its estimated size."""
    smodel = {s["id"]: s for s in model["streams"]}
    if h.kind == "loss":
        what = h.label.replace("unmetered loss of ", "")
        return f"Real loss of about {abs(b):,.0f} kg/h of {what} (not metered)"
    sid, _, rest = h.variable.partition(".")
    s = smodel.get(sid, {})
    name = s.get("name", sid)
    word = "high" if b > 0 else "low"
    if rest == "flow":
        tag = (s.get("flow") or {}).get("tag", h.variable)
        units = "kg/h" if (s.get("flow") or {}).get("basis") == "mass" else "m3/h"
        return f"Meter error: {tag} ({name}) reading {word} by {abs(b):,.3g} {units}"
    if rest == "rho":
        spec = s.get("density") or {}
        if isinstance(spec, dict) and spec.get("tag"):
            return f"Meter error: density {spec['tag']} ({name}) reading {word} by {abs(b):.3g} kg/m3"
        return f"Density used for {name} is off: {word} by {abs(b):.3g} kg/m3 (relation or its temperature)"
    if rest.startswith("w."):
        comp = rest[2:]
        tag = ((s.get("composition") or {}).get(comp) or {}).get("tag", comp)
        return f"Analyzer error: {tag} ({comp} in {name}) reading {word} by {abs(b) * 100:.2f} wt%"
    return f"{h.label}: {b:+.3g}"


def _fmt_mag(v, units):
    if units == "mass fraction":
        return f"{v * 100:+.2f} wt%"
    return f"{v:+,.1f} {units}"


def run(model: dict, out_dir: str | Path, base_dir: Path | None = None, model_path: str | Path | None = None,
        *, history_path: str | Path | None = None) -> dict:
    out = Path(out_dir)
    base_dir = base_dir or Path(".")

    def p(x):
        q = Path(x)
        return q if q.is_absolute() else (base_dir / q)

    tags = load_tags(p(model["data"]["tags"]))
    needed = _model_tags(model)
    history_source = model["data"]["history"] if history_path is None else str(history_path)
    history = p(history_source) if history_path is None else Path(history_path)
    wide, info = load_history(history, tags=sorted(needed),
                              grid=model["data"].get("grid", "1min"))
    problems = check_model(model, set(wide.columns))
    if problems:
        raise ValueError("the model is not ready:\n  " + "\n  ".join(problems))

    baseline = (model["baseline"]["start"], model["baseline"]["end"])
    b0, b1 = pd.Timestamp(baseline[0]), pd.Timestamp(baseline[1])
    if info.end < b0 or info.start > b1:
        raise ValueError(f"history does not overlap the saved baseline ({b0} to {b1}); "
                         "supply an export containing that period and the new readings")

    # -- data quality --------------------------------------------------------
    frozen = flag_frozen(wide, min_hours=6.0)
    quality = {
        "source": history_source, "shape": info.shape, "start": fmt.iso(info.start), "end": fmt.iso(info.end),
        "grid": info.grid, "tags_loaded": info.n_tags,
        "bad_fraction": {k: round(v, 4) for k, v in info.bad_fraction.items() if v > 0},
        "missing_fraction": {c: round(float(wide[c].isna().mean()), 4) for c in wide.columns
                             if wide[c].isna().mean() > 0.001},
        "frozen_stretches": {k: [[fmt.iso(a), fmt.iso(b)] for a, b in v] for k, v in frozen.items()},
    }

    # -- balances -----------------------------------------------------------
    prob, flows, invs = build_problem(model, wide, tags)
    R, results, x_ref = residual_series(prob)

    # absolute closure in the baseline, against stated meter accuracy
    cons = [c for c, _ in prob.constraints]
    closure = []
    base_mask = (R.index >= b0) & (R.index <= b1)
    for j, c in enumerate(cons):
        r_base = R.loc[base_mask, c].dropna()
        sig = []
        for res in [r for r, m in zip(results, base_mask) if m and r is not None]:
            J = prob.jac(res.x_meas)
            V = np.diag(res.sigma ** 2)
            sig.append(np.sqrt((J @ V @ J.T)[j, j]))
        unc = float(np.nanmedian(sig)) if sig else float("nan")
        env = prob.envelope_of.get(c)
        inflow = None
        if env and env != "property":
            e = next(e for e in model["envelopes"] if e["id"] == env)
            ins = e.get("_resolved", {}).get("in", [])
            if " total mass" in c or c.endswith("total mass"):
                inflow = float(np.nansum([np.nanmean(flows[s]["mass"]) for s in ins if flows[s].get("mass") is not None]))
            else:
                comp = c.split(": ", 1)[1]
                inflow = float(np.nansum([np.nanmean(flows[s]["mass"] * flows[s]["composition"][comp])
                                          for s in ins if comp in flows[s]["composition"]]))
        closure.append({
            "constraint": c, "baseline_mean": float(r_base.mean()), "baseline_sd": float(r_base.std()),
            "stated_uncertainty_1sigma": unc, "inflow": inflow,
            "baseline_closure_pct": (100.0 * float(r_base.mean()) / inflow) if inflow else None,
            "within_stated_accuracy": bool(abs(r_base.mean()) <= 2 * unc) if np.isfinite(unc) else None,
            "units": "kg/m3" if env == "property" else "kg/h",
        })

    # volumetric comparison: what the balance looks like on raw volumes
    vol_check = []
    smodel_all = {x["id"]: x for x in model["streams"]}
    for e in model["envelopes"]:
        res = e.get("_resolved")
        if not res:
            continue
        metered = [x for x in res["in"] + res["out"] if smodel_all[x].get("flow")]
        left_out = [x for x in res["in"] + res["out"] if x not in metered]
        ins_m = [x for x in res["in"] if x in metered]
        outs_m = [x for x in res["out"] if x in metered]
        if not ins_m or not outs_m or any(flows[x]["volume"] is None for x in metered):
            continue

        def mean_of(key, ids):
            return float(pd.Series(np.nansum([flows[x][key] for x in ids], axis=0),
                                   index=wide.index).loc[b0:b1].mean())

        vi, vo = mean_of("volume", ins_m), mean_of("volume", outs_m)
        mi, mo = mean_of("mass", ins_m), mean_of("mass", outs_m)
        vol_check.append({"envelope": e["id"], "volume_in_m3h": vi, "volume_out_m3h": vo,
                          "volume_gap_pct": 100 * (vi - vo) / vi,
                          "mass_in_kgh": mi, "mass_out_kgh": mo, "mass_gap_pct": 100 * (mi - mo) / mi,
                          "metered_streams_only": True, "left_out": left_out,
                          "note": "inventory change not included; baseline averages"})

    # reconciled flows over the baseline
    names = prob.names
    xs = np.array([r.x_rec for r, m in zip(results, base_mask) if m and r is not None])
    xm = np.array([r.x_meas for r, m in zip(results, base_mask) if m and r is not None])
    mts = np.array([r.mt for r, m in zip(results, base_mask) if m and r is not None])
    recon = []
    if len(xs):
        for i, n in enumerate(names):
            recon.append({"variable": n, "description": prob.kinds.get(n, n),
                          "measured": None if n in prob.free else float(np.nanmean(xm[:, i])),
                          "reconciled": float(np.nanmean(xs[:, i])),
                          "sigma": None if n in prob.free else float(np.nanmean(prob.sigmas.loc[b0:b1, n])),
                          "mean_normalised_adjustment": None if n in prob.free else float(np.nanmean(mts[:, i]))})
    gstats = [r.global_stat for r, m in zip(results, base_mask) if m and r is not None]
    dofs = [r.dof for r in results if r is not None]
    pvals = [r.p_value for r, m in zip(results, base_mask) if m and r is not None]

    # -- detection ------------------------------------------------------------
    hyps = hypotheses(prob, x_ref)
    theo = None
    res0 = next((r for r in results if r is not None), None)
    if res0 is not None:
        J0 = prob.jac(res0.x_meas)
        theo = J0 @ np.diag(res0.sigma ** 2) @ J0.T
    # Work in % of throughput: a meter error that is a fixed share of reading then
    # looks the same at every production rate, so a rate change is not an alarm.
    scale_mean = prob.scales.mean().replace(0, np.nan).fillna(1.0)
    pct = prob.scales.copy()
    for c in pct.columns:
        if prob.envelope_of.get(c) == "property":
            pct[c] = 100.0
    Rn = R / pct * 100.0
    norm = np.array([100.0 / (100.0 if prob.envelope_of.get(c) == "property" else scale_mean[c])
                     for c in R.columns])
    from .reconcile import Hypothesis as _H
    hyps = [_H(key=h.key, label=h.label, kind=h.kind, variable=h.variable, envelope=h.envelope,
               signature=h.signature * norm) for h in hyps]
    if theo is not None:
        theo = theo * np.outer(norm, norm)
    det, incidents = detect(Rn, hyps, prob.kinds, baseline,
                            window=model.get("windows", {}).get("detect", "24h"),
                            alpha=model.get("detection", {}).get("alpha", 0.001),
                            min_hours=model.get("detection", {}).get("min_hours", 12.0),
                            theoretical_cov=theo)
    drift_result = drift(det, Rn, hyps, prob.kinds, window=model.get("windows", {}).get("detect", "24h"))
    hmap = {h.key: h for h in hyps}
    smodel = {s["id"]: s for s in model["streams"]}
    if drift_result and drift_result.get("significant"):
        top = drift_result["ranking"][0]
        days = drift_result["days"]
        drift_result["finding"] = (_finding(hmap[top["key"]], top["rate_per_day"] * days, model)
                                   + f" by the end of {days:.0f} days, growing steadily")
        drift_result["runner_up"] = (_finding(hmap[drift_result["ranking"][1]["key"]],
                                              drift_result["ranking"][1]["rate_per_day"] * days, model)
                                     if len(drift_result["ranking"]) > 1 else None)

    for inc in incidents:
        group = [inc.best] + inc.equivalent
        # Evidence from outside the balance: does each candidate flowmeter follow its
        # control valve? A meter that follows it reads the real flow and is cleared;
        # one that leaves it is the likely error. Agreement on one meter says nothing
        # about the others, and nothing about a loss on its own.
        cleared, convicted = set(), []
        for key in group:
            h = hmap[key]
            if h.kind != "bias" or not h.variable.endswith(".flow"):
                continue
            sid = h.variable.split(".")[0]
            s = smodel[sid]
            for v in s.get("valves", []):
                if v.get("position_tag") and v["position_tag"] in wide.columns and s.get("flow"):
                    ev = valve_evidence(wide[s["flow"]["tag"]], wide[v["position_tag"]], baseline,
                                        inc.start, inc.end, before=min(inc.onset, inc.start - pd.Timedelta("6h")))
                    if ev.get("usable"):
                        mc, vc = ev["meter_change"], ev["valve_implied_change"]
                        scale = max(abs(mc), abs(vc), 3 * ev["fit_sd"] / np.sqrt(24), 1e-9)
                        agree = abs(mc - vc) < 0.5 * scale
                        inc.evidence.append(
                            f"{s['flow']['tag']} changed by {mc:+.3g} against the two days before the onset; its valve "
                            f"{v['tag']} ({v['position_tag']}) moved {ev['valve_pos_change']:+.2f} and implies "
                            f"{vc:+.3g}. "
                            + (f"Meter and valve agree: {s['flow']['tag']} reads the real flow." if agree else
                               "Meter and valve disagree: the reading is not following the flow the valve passes."))
                        if agree:
                            cleared.add(key)
                        else:
                            convicted.append((abs(mc - vc) / scale, key))
                    elif ev.get("reason"):
                        inc.evidence.append(f"Valve check on {s['flow']['tag']} not possible: {ev['reason']}.")
        rank = {k: t for k, t, _ in inc.ranking}
        remaining = [k for k in group if k not in cleared]
        decided = False
        if convicted:
            verdict_key = max(convicted)[1]
            decided = True
        elif cleared and remaining:
            verdict_key = max(remaining, key=lambda k: rank.get(k, 0.0))
            decided = len(remaining) == 1
        else:
            verdict_key = inc.best
        if not decided:
            # Among meter biases the balances cannot separate, the more credible one needs
            # the smaller error for its stated accuracy (a mag meter off by 15 sigma before
            # a water density relation off by 70).
            def sigmas_off(k):
                h = hmap[k]
                if h.kind != "bias" or h.variable not in prob.sigmas.columns:
                    return None
                sd = float(np.nanmean(prob.sigmas.loc[inc.start:inc.end, h.variable]))
                bk = float(np.nanmedian(det.loc[inc.start:inc.end, f"b:{k}"]))
                return abs(bk) / sd if sd > 0 else None
            if hmap[verdict_key].kind == "bias":
                cands = [(sigmas_off(k), k) for k in remaining if sigmas_off(k) is not None]
                if cands:
                    verdict_key = min(cands)[1]
        inc.alternatives = [k for k in remaining if k != verdict_key] if not decided else []
        inc.verdict_key = verdict_key
        inc.utility_moved = []
        if hmap[verdict_key].kind == "loss":
            env = hmap[verdict_key].envelope
            e = next(x for x in model["envelopes"] if x["id"] == env)
            watch = {t: wide[t] for t in e.get("watch_tags", []) if t in wide.columns}
            for tag, z in utility_evidence(watch, baseline, inc.start, inc.end)[:3]:
                if abs(z) > 4:
                    inc.utility_moved.append(tag)
                    inc.evidence.append(f"{tag} moved {z:+.0f} standard deviations from baseline during the "
                                        f"incident: material may be leaving through that route.")
            if not any("standard deviations" in x for x in inc.evidence) and e.get("watch_tags"):
                inc.evidence.append("No utility-side measurement moved: the loss is to a route with no "
                                    "instrument (drain, vent, seal, spill).")
        if verdict_key != inc.best and decided:
            inc.evidence.append(f"The balance alone could not separate {hmap[inc.best].label} from "
                                f"{hmap[verdict_key].label}; the evidence above decided it.")
        # magnitude of the verdict
        b = det.loc[inc.start:inc.end, f"b:{verdict_key}"]
        inc.magnitude = float(np.nanmedian(b))
        from .diagnose import _units_for
        inc.magnitude_units = _units_for(hmap[verdict_key], prob.kinds)
        inc.verdict = _finding(hmap[verdict_key], inc.magnitude, model)
        if inc.alternatives:
            alts = []
            for k in inc.alternatives:
                bk = float(np.nanmedian(det.loc[inc.start:inc.end, f"b:{k}"]))
                alts.append(_finding(hmap[k], bk, model))
            inc.verdict += ". Equally consistent with the balances: " + "; or ".join(alts)
            inc.evidence.append("Nothing outside the balances separates these explanations: check each "
                                "instrument or route in the field.")

    # -- write ---------------------------------------------------------------
    fmt.clear_outputs(out)
    sup = out / fmt.SUPPORT
    sup.mkdir(parents=True, exist_ok=True)
    R.to_csv(sup / "constraint_residuals_hourly.csv")
    det.to_csv(sup / "detection.csv")
    prob.values.to_csv(sup / "measured_variables_hourly.csv")
    mass_tbl = pd.DataFrame({sid: pd.Series(f["mass"], index=wide.index).resample("1D").mean()
                             for sid, f in flows.items() if f.get("mass") is not None})
    mass_tbl.to_csv(sup / "stream_mass_flows_daily.csv")
    measured_mean = {r["variable"]: r["measured"] for r in recon}
    inflow_of = {c["constraint"].split(": ")[0]: c["inflow"] for c in closure
                 if c["constraint"].endswith("total mass") and c["inflow"]}
    data_end = pd.Timestamp(info.end)
    tag_info = tags                     # the tag dictionary; `tags` is reused below for a finding's tags

    # -- findings: one per incident, plus drift, in the shared finding format ---
    threshold = det.attrs.get("threshold")
    plots = [f"{fmt.SUPPORT}/{f}" for f in ("chart_closure.png", "chart_detection.png")]
    inc_rows, findings = [], []
    for n, i in enumerate(incidents, 1):
        h = hmap[i.verdict_key]
        d = _describe(h, model)
        alt_desc = [_describe(hmap[k], model) for k in i.alternatives]
        tags = list(dict.fromkeys(d["tags"] + [t for a in alt_desc for t in a["tags"]]))
        checks = list(dict.fromkeys(d["checks"] + [c for a in alt_desc for c in a["checks"]]))
        category = ("Unresolved" if i.alternatives else
                    "Material loss" if d["kind"] == "unmetered_loss" else "Instrument error")
        sev = fmt.severity(i.peak_stat, threshold)
        fid = f"{fmt.TOOL}-{n}"
        hours = (i.end - i.start) / pd.Timedelta("1h")
        # size as a share of what it is measured against: the reading for an
        # instrument, the envelope's inflow for a loss; none for a mass fraction
        if h.kind == "loss":
            ref = inflow_of.get(h.envelope)
        elif i.magnitude_units != "mass fraction":
            ref = measured_mean.get(h.variable)
        else:
            ref = None
        size_pct = 100.0 * abs(i.magnitude) / abs(ref) if ref else None
        env_id = h.envelope if h.kind == "loss" else d["unit"]
        env = next((e for e in model["envelopes"] if e["id"] == env_id), {})
        sid = h.variable.split(".")[0] if h.variable else None
        ongoing = bool(i.persisting or (data_end - i.end) <= pd.Timedelta("3h"))
        row = {
            "id": fid, "kind": d["kind"], "category": category, "severity": sev,
            "start": fmt.iso(i.start), "end": fmt.iso(i.end), "onset_estimate": fmt.iso(i.onset),
            "peak_statistic": i.peak_stat, "verdict": i.verdict, "explained_by_verdict": i.explained,
            "magnitude": i.magnitude, "magnitude_units": i.magnitude_units,
            "magnitude_text": _fmt_mag(i.magnitude, i.magnitude_units), "shape": i.shape,
            "best_by_balance": i.best_label,
            "indistinguishable_by_balance": [hmap[k].label for k in i.equivalent],
            "alternatives": [hmap[k].label for k in i.alternatives],
            "ranking": [{"hypothesis": hmap[k].label, "mean_glr": t, "size": b} for k, t, b in i.ranking],
            "persisting": i.persisting,
            "ongoing_at_end_of_data": ongoing,
            "hypothesis": h.label,
            "variable": h.variable,
            "stream": smodel[sid].get("name", sid) if sid in smodel else None,
            "envelope": env_id,
            "equipment": env.get("equipment", []),
            "size_pct": size_pct,
            "size_pct_of": None if size_pct is None else ("inflow" if h.kind == "loss" else "reading"),
            "utility_tags_moved": i.utility_moved,
            "utility_tag_descriptions": {t: getattr(tag_info.get(t), "description", None) or None for t in i.utility_moved},
            "alternative_tags": [t for a in alt_desc for t in a["tags"]],
            "tags": tags,
            "evidence": i.evidence,
            "checks": checks,
        }
        inc_rows.append(row)
        text = (f"{i.verdict}. The balances left normal from {_fmt_time(i.start)} to {_fmt_time(i.end)} "
                f"({hours:.0f} h), with the onset estimated at {_fmt_time(i.onset)}. Size {row['magnitude_text']} "
                f"({i.shape}).")
        if i.explained is not None:
            text += f" This explanation accounts for {i.explained * 100:.0f} % of the change in the balances."
        if ongoing:
            text += " It was still present at the end of the data."
        findings.append({
            "id": fid, "kind": d["kind"], "category": category, "unit": d["unit"],
            "start": row["start"], "end": row["end"], "hours": hours, "severity": sev,
            "tags": tags, "summary": text,
            "statistic": {"name": "peak detection statistic (GLR)",
                          "value": i.peak_stat, "limit": threshold},
            "evidence": {k: row[k] for k in ("onset_estimate", "verdict", "magnitude", "magnitude_units", "shape",
                                             "explained_by_verdict", "best_by_balance",
                                             "indistinguishable_by_balance", "alternatives", "ranking",
                                             "persisting")} | {"notes": i.evidence},
            "context_changes": [],
            "checks": checks,
            "plots": plots,
        })
    drift_out = fmt.normalise_drift(drift_result)
    if drift_out["significant"] and drift_result.get("ranking"):
        h = hmap[drift_result["ranking"][0]["key"]]
        d = _describe(h, model)
        findings.append({
            "id": f"{fmt.TOOL}-{len(findings) + 1}", "kind": "calibration_drift", "category": "Calibration drift",
            "unit": d["unit"], "start": quality["start"], "end": quality["end"],
            "hours": (drift_result.get("days") or 0) * 24, "severity": None, "tags": d["tags"],
            "summary": (f"Slow drift over the record, outside the incidents. Best explanation: "
                        f"{drift_result['finding']}. Next best: {drift_result.get('runner_up') or 'none'}. "
                        "A candidate for the next calibration round, not a fault."),
            "statistic": {"name": "drift likelihood ratio", "value": drift_result.get("statistic"), "limit": None},
            "evidence": {k: drift_out[k] for k in ("explained_by_best", "slopes_per_day", "change_over_record",
                                                   "ranking", "runner_up")},
            "context_changes": [],
            "checks": d["checks"],
            "plots": [f"{fmt.SUPPORT}/chart_closure.png"],
        })
    by_cat, by_kind = {}, {}
    for f in findings:
        by_cat[f["category"]] = by_cat.get(f["category"], 0) + 1
        by_kind[f["kind"]] = by_kind.get(f["kind"], 0) + 1
    within = [c["within_stated_accuracy"] for c in closure if c["within_stated_accuracy"] is not None]

    summary = fmt.header(model, history, p(model["data"]["tags"]), model_path, history_source=history_source) | {
        "summary": {"findings": len(findings), "incidents": len(inc_rows), "by_category": by_cat,
                    "by_kind": by_kind, "balances": len(closure),
                    "balances_within_stated_accuracy": sum(bool(x) for x in within),
                    "drift_significant": drift_out["significant"]},
        "findings": findings,
        "data_quality": quality,
        "envelopes": [{"id": e["id"], "equipment": e.get("equipment", []),
                       "in": e.get("_resolved", {}).get("in", []), "out": e.get("_resolved", {}).get("out", []),
                       "inventories": e.get("_resolved", {}).get("inventories", [])}
                      for e in model["envelopes"]],
        "constraints": cons,
        "baseline": {"start": fmt.iso(b0), "end": fmt.iso(b1)},
        "baseline_closure": closure,
        "volume_vs_mass": vol_check,
        "reconciliation_baseline": recon,
        "baseline_global_test": {"mean_statistic": float(np.nanmean(gstats)) if gstats else None,
                                 "dof": int(np.median(dofs)) if dofs else 0,
                                 "share_of_windows_failing_at_5pct": float(np.mean(np.array(pvals) < 0.05)) if pvals else None},
        "detection": {"window": model.get("windows", {}).get("detect", "24h"),
                      "threshold": det.attrs.get("threshold"), "dof": det.attrs.get("dof")},
        "incidents": inc_rows,
        "drift": drift_out,
        "notes": list(prob.notes),
        "files": [],
    }
    summary = fmt.clean(summary)
    summary["takeaways"], summary["actions"] = build_takeaways(summary)
    fmt.write(summary, out)
    return {"summary": summary, "R": R, "det": det, "flows": flows, "invs": invs, "wide": wide,
            "prob": prob, "incidents": incidents}
