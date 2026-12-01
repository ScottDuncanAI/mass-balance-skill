"""Mass balance skill: command line.

    python mb.py doctor
    python mb.py streams  --kg <graph.json | kg dir | .graphml>
    python mb.py draft    --kg <...> --tags <tags.csv> --data <history> --out model.json
    python mb.py check    --model model.json [--data <history>]
    python mb.py run      --model model.json [--data <history>] --out <results dir> [--open]
    python mb.py note     --results <results dir> "text"

Paths inside model.json are relative to the model file's folder.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _doctor(_):
    ok = True
    for mod in ("numpy", "pandas", "scipy", "matplotlib", "pyarrow"):
        try:
            __import__(mod)
            print(f"  ok   {mod}")
        except ImportError:
            ok = False
            print(f"  MISSING {mod}: pip install -r requirements.txt")
    print("ready" if ok else "install the missing packages first")
    return 0 if ok else 1


def _streams(a):
    from massbal.kg import extract_streams, level_instruments, load_graph

    g = load_graph(a.kg)
    print(f"{g.plant}")
    for s in extract_streams(g):
        flag = "UTILITY " if s.utility else ""
        print(f"  {s.id}  {flag}{s.describe()}")
        if s.instruments:
            print(f"        instruments: {', '.join(s.instruments)}")
        if s.control_valves:
            print(f"        valves: {', '.join(s.control_valves)}")
        if s.machines:
            print(f"        via: {', '.join(s.machines)}")
    for eq, insts in level_instruments(g).items():
        print(f"  level on {eq}: {', '.join(insts)}")
    return 0


def _draft(a):
    from massbal.data import history_tags, load_tags
    from massbal.kg import load_graph
    from massbal.model import draft_model, save_model

    out = Path(a.out).resolve()
    base = out.parent

    def rel(x):
        try:
            return str(Path(x).resolve().relative_to(base)).replace("\\", "/")
        except ValueError:
            return str(Path(x).resolve())

    g = load_graph(a.kg)
    tags = load_tags(a.tags)
    data_tags = history_tags(a.data)
    m = draft_model(g, tags, data_tags, rel(a.data), rel(a.tags), rel(a.kg))
    save_model(m, out)
    from massbal.model import check_model

    todo = [p for p in check_model(m, data_tags) if "TODO" in p]
    print(f"draft written to {out}")
    print(f"{len(m['streams'])} streams ({sum(1 for s in m['streams'] if s['utility'])} look like utilities), "
          f"{len(m['inventories'])} inventories, components: {', '.join(m['components']) or 'none'}")
    print(f"{len(todo)} items to complete:")
    for t in todo:
        print("  " + t)
    return 0


def _check(a):
    from massbal.data import history_tags
    from massbal.model import check_model, load_model

    path = Path(a.model).resolve()
    m = load_model(path)
    data = Path(a.data) if a.data is not None else path.parent / m["data"]["history"]
    problems = check_model(m, history_tags(data))
    if problems:
        print("not ready:")
        for p in problems:
            print("  " + p)
        return 1
    print("model complete")
    return 0


def _run(a):
    from massbal.model import load_model
    from massbal.pipeline import run
    from massbal.report import write_report

    path = Path(a.model).resolve()
    m = load_model(path)
    out = Path(a.out).resolve()
    res = run(m, out, base_dir=path.parent, model_path=path, history_path=a.data)
    md, html = write_report(res, out)
    s = res["summary"]
    print(f"{len(s['incidents'])} incidents")
    for i in s["incidents"]:
        print(f"  {i['id']}  {i['start'][:16]} -> {i['end'][:16]}  {i['verdict']}  {i['magnitude_text']}")
    print("\nKey takeaways:")
    for t in s["takeaways"]:
        print(f"  - {t}")
    print("Actions:")
    for k, t in enumerate(s["actions"], 1):
        print(f"  {k}. {t}")
    print(f"\nOpen this file: {html}")
    print(f"(supporting files: {out / 'supporting_files'})")
    if a.open:
        _open(html)
    return 0


def _open(html):
    import webbrowser

    try:
        webbrowser.open(Path(html).resolve().as_uri())
    except Exception:            # no browser here (a remote session): the path above is enough
        pass


def _note(a):
    """Add an engineer's note to a finished run, and rewrite the report with it."""
    from massbal.report import render
    from massbal.result import read, write

    out = Path(a.results).resolve()
    r = read(out)
    if a.clear:
        r["engineer_notes"] = []
    if a.text:
        r["engineer_notes"] = r.get("engineer_notes", []) + [a.text.strip()]
    write(r, out)
    _, html = render(out)
    print(f"{len(r['engineer_notes'])} engineer's note(s). Open this file: {html}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="mb.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor")
    s = sub.add_parser("streams")
    s.add_argument("--kg", required=True)
    d = sub.add_parser("draft")
    d.add_argument("--kg", required=True)
    d.add_argument("--tags", required=True)
    d.add_argument("--data", required=True)
    d.add_argument("--out", default="model.json")
    c = sub.add_parser("check")
    c.add_argument("--model", required=True)
    r = sub.add_parser("run")
    r.add_argument("--model", required=True)
    for parser in (c, r):
        parser.add_argument("--data", metavar="HISTORY", help="Use this historian export for this invocation")
    r.add_argument("--out", default="mass_balance_results")
    r.add_argument("--open", action="store_true", help="Open the report in the default browser when done")
    nt = sub.add_parser("note", help="Add an engineer's note to the key takeaways of a finished run")
    nt.add_argument("--results", required=True, help="The run's output folder")
    nt.add_argument("text", nargs="?", default="")
    nt.add_argument("--clear", action="store_true", help="Remove earlier notes first")
    a = ap.parse_args(argv)
    return {"doctor": _doctor, "streams": _streams, "draft": _draft, "check": _check, "run": _run,
            "note": _note}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
