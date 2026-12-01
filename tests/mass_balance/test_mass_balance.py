"""Known-answer tests for the mass balance skill."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "skills" / "mass-balance" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from massbal.data import load_history, load_tags  # noqa: E402
from massbal.kg import extract_streams, load_graph  # noqa: E402
from massbal.model import check_model, draft_model, map_tag  # noqa: E402
from massbal.pipeline import run  # noqa: E402
from massbal.properties import density  # noqa: E402
from massbal.units import quantity_of, to_base  # noqa: E402

import synth  # noqa: E402


# -- units and properties ----------------------------------------------------

def test_units_are_recognised_and_converted():
    assert quantity_of("kg/h") == "mass_flow"
    assert quantity_of("m3/h") == "volume_flow"
    assert quantity_of("USGPM") == "volume_flow"
    assert quantity_of("kg/m3") == "density"
    assert quantity_of("wt%") == "fraction"
    assert quantity_of("degF") == "temperature"
    assert quantity_of("%") == "percent"
    assert to_base(1.0, "t/h") == pytest.approx(1000.0)
    assert to_base(100.0, "gpm") == pytest.approx(22.7124707)
    assert to_base(50.0, "wt%") == pytest.approx(0.5)
    assert to_base(212.0, "degF") == pytest.approx(100.0)
    assert to_base(1.0, "lb/h") == pytest.approx(0.45359237)


def test_water_density_matches_tables():
    assert float(density("water", 0, 20.0)) == pytest.approx(998.2, abs=0.1)
    assert float(density("water", 0, 60.0)) == pytest.approx(983.2, abs=0.1)


def test_linear_relation():
    rho = density("linear_wT", 0.5, 76.0, {"a": 1000, "b": 1100, "c": 0.00045, "Tref": 20})
    assert float(rho) == pytest.approx(1510.9, abs=0.5)


# -- loading -------------------------------------------------------------------

def test_long_data_is_not_interpolated_across_bad_quality(tmp_path):
    t = pd.date_range("2025-01-01", periods=5, freq="10min", tz="UTC")
    df = pd.DataFrame({"tag": "X", "timestamp": t, "value": [0, 10, 20, 30, 40], "quality": [0, 0, 2, 0, 0]})
    df.to_csv(tmp_path / "h.csv", index=False)
    wide, info = load_history(tmp_path / "h.csv", grid="5min")
    assert info.shape == "long"
    x = wide["X"]
    assert x.iloc[1] == pytest.approx(5.0)              # interpolated between good samples
    assert np.isnan(x.loc[t[2]])                        # the bad sample breaks the line
    assert np.isnan(x.loc[t[2] + pd.Timedelta("5min")])


def test_wide_data(tmp_path):
    t = pd.date_range("2025-01-01", periods=120, freq="1min")
    pd.DataFrame({"timestamp": t, "A": np.arange(120.0), "B": 1.0}).to_csv(tmp_path / "w.csv", index=False)
    wide, info = load_history(tmp_path / "w.csv", grid="10min")
    assert info.shape == "wide"
    assert wide["A"].iloc[0] == pytest.approx(4.5)


# -- topology and drafting ------------------------------------------------------

def test_topology_streams_and_mapping(tmp_path):
    synth.make_plant(tmp_path, days=1)
    g = load_graph(tmp_path / "topology.json")
    streams = extract_streams(g)
    names = {s.describe() for s in streams}
    assert "TK-1 -> product to storage" in names          # the pump is folded in
    prod = next(s for s in streams if s.dst_label == "product to storage")
    assert "FV-103" in prod.control_valves
    assert map_tag("FT-101", ["FIC-101"], {"FIC-101.PV", "FIC-101.OP", "FIC-101.SP"}) == ["FIC-101.PV"]


def _model(tmp_path, **kw):
    synth.make_plant(tmp_path, **kw)
    g = load_graph(tmp_path / "topology.json")
    tags = load_tags(tmp_path / "tags.csv")
    data_tags = set(pd.read_csv(tmp_path / "history.csv", usecols=["tag"])["tag"].unique())
    m = draft_model(g, tags, data_tags, "history.csv", "tags.csv", "topology.json")
    todo = check_model(m, data_tags)
    assert any("TODO" in t for t in todo)                 # the draft asks for what it cannot know
    m = synth.complete_model(m)
    assert check_model(m, data_tags) == []
    return m


def test_clean_plant_closes_and_raises_no_incident(tmp_path):
    m = _model(tmp_path, fault=None)
    res = run(m, tmp_path / "out", base_dir=tmp_path)
    s = res["summary"]
    total = next(c for c in s["baseline_closure"] if c["constraint"].endswith("total mass"))
    assert abs(total["baseline_closure_pct"]) < 0.3
    assert total["within_stated_accuracy"]
    assert s["incidents"] == []


def test_volume_balance_misses_mass_balance_closes(tmp_path):
    m = _model(tmp_path, fault=None, days=15)
    s = run(m, tmp_path / "out", base_dir=tmp_path)["summary"]
    v = s["volume_vs_mass"][0]
    assert abs(v["mass_gap_pct"]) < 0.3
    assert v["volume_in_m3h"] > 0 and v["volume_out_m3h"] > 0


def test_product_meter_error_is_found_and_sized(tmp_path):
    m = _model(tmp_path, fault="product_meter_low", size=0.15)
    s = run(m, tmp_path / "out", base_dir=tmp_path)["summary"]
    assert len(s["incidents"]) == 1
    inc = s["incidents"][0]
    assert "FI-103" in inc["verdict"] and "low" in inc["verdict"]
    assert inc["magnitude"] == pytest.approx(-0.15, rel=0.3)
    assert pd.Timestamp(inc["onset_estimate"]) < pd.Timestamp("2025-01-19 12:00", tz="UTC")


def test_real_loss_is_told_from_a_meter_error_by_the_valve(tmp_path):
    m = _model(tmp_path, fault="leak", size=150.0)
    s = run(m, tmp_path / "out", base_dir=tmp_path)["summary"]
    assert len(s["incidents"]) == 1
    inc = s["incidents"][0]
    assert inc["verdict"].startswith("Real loss")
    assert inc["magnitude"] == pytest.approx(150.0, rel=0.3)


def test_analyzer_error_opens_only_the_component_balance(tmp_path):
    m = _model(tmp_path, fault="product_analyzer_high", size=0.6)
    s = run(m, tmp_path / "out", base_dir=tmp_path)["summary"]
    assert len(s["incidents"]) == 1
    assert "AI-103" in s["incidents"][0]["verdict"]


def test_report_is_written(tmp_path):
    from massbal.report import write_report

    m = _model(tmp_path, fault=None, days=15)
    res = run(m, tmp_path / "out", base_dir=tmp_path)
    md, html = write_report(res, tmp_path / "out")
    assert html.parent == tmp_path / "out" and md.parent.name == "supporting_files"
    assert md.exists() and html.exists()
    assert "data:image/png;base64" in html.read_text(encoding="utf-8")


def test_cli_reuses_saved_model_with_a_new_export(tmp_path, monkeypatch, capsys):
    import hashlib

    import mb
    from massbal.model import save_model

    unit = tmp_path / "unit"
    model = _model(unit, days=11)
    model_path = unit / "model.json"
    save_model(model, model_path)
    saved = model_path.read_bytes()

    # The model and tag dictionary live in the unit folder. The caller has a newer export.
    monkeypatch.chdir(tmp_path)
    history = pd.read_csv(unit / "history.csv").pivot(index="timestamp", columns="tag", values="value")
    new_end = pd.Timestamp(history.index[-1]) + pd.Timedelta(minutes=1)
    history.loc[str(new_end)] = history.iloc[-1]
    latest = Path("latest.csv")
    history.to_csv(latest)
    args = ["--model", str(model_path), "--data", str(latest)]

    assert mb.main(["check", *args]) == 0
    out = tmp_path / "results"
    assert mb.main(["run", *args, "--out", str(out)]) == 0
    result = _read(out)
    assert result["inputs"]["history"] == str(latest)
    assert result["inputs"]["history_sha256"] == hashlib.sha256(latest.read_bytes()).hexdigest()
    assert result["data_quality"]["source"] == str(latest)
    assert pd.Timestamp(result["data_quality"]["end"]) == new_end
    assert result["model"] == model
    assert model_path.read_bytes() == saved

    history.tail(2).to_csv(latest)
    with pytest.raises(ValueError, match="saved baseline"):
        mb.main(["run", *args, "--out", str(out)])
    assert _read(out) == result

    history.drop(columns="FI-103").to_csv(latest)
    assert mb.main(["check", *args]) == 1
    assert "FI-103" in capsys.readouterr().out
    with pytest.raises(ValueError, match="FI-103"):
        mb.main(["run", *args, "--out", str(out)])
    assert _read(out) == result
    assert model_path.read_bytes() == saved


# -- the pid-to-kg graph ----------------------------------------------------------

def test_reads_a_pid_to_kg_graph():
    sys.path.insert(0, str(ROOT / "skills" / "pid-to-kg" / "scripts"))
    from pidkg.build import build_graph, load_extractions

    fx = ROOT / "tests" / "pid_to_kg" / "fixtures" / "mini_plant" / "extract"
    kg = build_graph(load_extractions(fx), "mini", "Mini plant", "mini.pdf")
    import json
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "graph.json"
        p.write_text(kg.model_dump_json(), encoding="utf-8")
        streams = extract_streams(load_graph(p))
    assert streams, "no streams extracted from the pid-to-kg fixture"


def test_valve_check_needs_flow_to_follow_the_valve():
    """On a tight flow loop the reading sits at setpoint: the valve check must decline."""
    from massbal.diagnose import valve_evidence
    rng = np.random.default_rng(1)
    idx = pd.date_range("2024-01-01", periods=20 * 24 * 60, freq="1min")
    pos = pd.Series(50 + np.cumsum(rng.normal(0, 0.02, len(idx))), index=idx)
    base = ("2024-01-01", "2024-01-15")
    controlled = pd.Series(10 + rng.normal(0, 0.05, len(idx)), index=idx)
    assert not valve_evidence(controlled, pos, base, "2024-01-17", "2024-01-19")["usable"]
    follows = 0.2 * pos + pd.Series(rng.normal(0, 0.05, len(idx)), index=idx)
    ev = valve_evidence(follows, pos, base, "2024-01-17", "2024-01-19")
    assert ev["usable"] and ev["r2"] > 0.5


def test_a_long_change_is_capped_and_does_not_hide_the_next():
    from massbal.diagnose import detect
    from massbal.reconcile import Hypothesis
    rng = np.random.default_rng(2)
    idx = pd.date_range("2024-01-01", periods=80 * 24, freq="1h", tz="UTC")
    x = rng.normal(0, 1.0, len(idx))
    t = np.arange(len(idx)) / 24
    x[(t >= 20)] += 8.0            # a change that is never corrected
    x[(t >= 55) & (t < 60)] += 8.0  # a second event on top of it
    R = pd.DataFrame({"c": x}, index=idx)
    h = Hypothesis(key="bias:c", label="bias c", kind="bias", variable="c", envelope="e",
                   signature=np.array([1.0]))
    det, inc = detect(R, [h], {}, (idx[0], idx[14 * 24]), max_alarm_days=10)
    assert inc[0].persisting
    starts = [(i.start - idx[0]) / pd.Timedelta("1D") for i in inc]
    assert any(54 <= s <= 57 for s in starts), starts


# -- the output: results.json, the report, the folder ---------------------------

def _read(out):
    import json

    def no_nan(x):
        raise ValueError(f"non-standard JSON number {x}")

    return json.loads((out / "supporting_files" / "results.json").read_text(encoding="utf-8"),
                      parse_constant=no_nan)


def test_results_json_has_the_fixed_format(tmp_path):
    from massbal import result as fmt
    from massbal.report import write_report

    m = _model(tmp_path, fault="product_meter_low", size=0.15)
    out = tmp_path / "out"
    out.mkdir()
    (out / "results.json").write_text("stale")                       # 1.0 layout, from an earlier run
    (out / "chart_detection.png").write_bytes(b"stale")
    res = run(m, out, base_dir=tmp_path)
    write_report(res, out)

    r = _read(out)
    fmt.validate(r)
    assert r["schema_version"] == fmt.SCHEMA_VERSION and r["tool"] == "mass-balance"
    assert list(r)[:len(fmt.TOP_KEYS)] == list(fmt.TOP_KEYS)
    assert r["model"]["plant"] == m["plant"] and r["inputs"]["history_sha256"]
    assert r["summary"]["incidents"] == 1
    f = r["findings"][0]
    assert f["id"] == r["incidents"][0]["id"] == "mass-balance-1"
    assert f["kind"] == "meter_bias" and f["category"] == "Instrument error"
    assert "FI-103" in f["tags"] and f["checks"]
    for t in (f["start"], f["end"], r["baseline"]["start"], r["data_quality"]["start"]):
        assert "T" in t and pd.Timestamp(t).tzinfo is not None
    assert set(r["drift"]) == set(fmt.DRIFT_KEYS)
    # one file for people at the top, everything else underneath, nothing stale
    top = sorted(x.name for x in out.iterdir())
    assert top == ["mass_balance_report.html", "supporting_files"]
    assert set(r["files"]) <= set(fmt.OUTPUT_FILES) and "mass_balance_report.html" in r["files"]
    assert (out / "supporting_files" / "README.txt").is_file()


def test_takeaways_name_the_instrument_and_the_action(tmp_path):
    from massbal.report import write_report

    m = _model(tmp_path, fault="product_meter_low", size=0.15)
    out = tmp_path / "out"
    write_report(run(m, out, base_dir=tmp_path), out)
    r = _read(out)
    assert r["takeaways"][0].startswith("**In normal operation")
    err = [t for t in r["takeaways"] if t.startswith("**Instrument error")]
    assert len(err) == 1 and "FI-103" in err[0] and " low " in err[0]
    assert any("FI-103" in a for a in r["actions"])
    html = (out / "mass_balance_report.html").read_text(encoding="utf-8")
    assert html.index("Key takeaways") < html.index("Actions") < html.index("Incidents") < html.index("Technical details")


def test_a_real_loss_leads_the_actions(tmp_path):
    from massbal.report import write_report

    m = _model(tmp_path, fault="leak", size=150.0)
    out = tmp_path / "out"
    write_report(run(m, out, base_dir=tmp_path), out)
    r = _read(out)
    assert any(t.startswith("**Real loss of material") for t in r["takeaways"])
    assert r["actions"][0].startswith(("Walk down", "Look for a leak"))


def test_a_clean_run_still_has_every_key(tmp_path):
    from massbal import result as fmt

    m = _model(tmp_path, fault=None, days=15)
    run(m, tmp_path / "out", base_dir=tmp_path)
    r = _read(tmp_path / "out")
    fmt.validate(r)
    assert r["findings"] == [] and r["incidents"] == [] and r["summary"]["findings"] == 0
    assert any(t.startswith("**No incidents") for t in r["takeaways"])
    assert r["actions"]


def test_an_engineers_note_is_added_to_the_report(tmp_path):
    import mb
    from massbal.report import write_report

    m = _model(tmp_path, fault=None, days=15)
    out = tmp_path / "out"
    write_report(run(m, out, base_dir=tmp_path), out)
    assert mb.main(["note", "--results", str(out), "The May 2 dip lines up with a planned rate change."]) == 0
    r = _read(out)
    assert r["engineer_notes"] == ["The May 2 dip lines up with a planned rate change."]
    assert "Engineer&#x27;s note" in (out / "mass_balance_report.html").read_text(encoding="utf-8")
