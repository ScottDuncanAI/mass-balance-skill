---
name: mass-balance
description: Performs a mass balance on a chemical or process plant from historian data and its process context (a knowledge graph, a P&ID or PFD, a tag list, a process description). Converts every meter to a mass basis (density, temperature, composition), includes vessel inventory changes, reconciles the measurements against the total and component balances, and finds meter errors, analyzer drift and real material losses with their timing and size. Use when the user asks for a mass balance, material balance, component balance, balance closure, data reconciliation, unaccounted losses, yield or shrinkage, which flowmeter is wrong, or whether material is going missing. Reuses an existing balance model for new historian exports. During initial setup it can build a graph from a P&ID or PFD PDF with the bundled pid-to-kg skill.
---

# Mass balance

The scripts do the arithmetic: unit conversion, the volume-to-mass basis, inventories, reconciliation, gross error tests, detection and charts. You do the engineering judgement: which streams cross the balance boundary, which are utilities, where densities and accuracies come from, and whether the findings make physical sense. Show the user every judgement call and ask them to confirm the ones that matter.

All scripts live in `scripts/` next to this file. Run them with full paths. Work in a folder in the user's directory, for example `mass_balance/<plant>`, and give every `--out` as an absolute path inside that folder, so nothing is written into the skill's own folder.

**First-time setup (reuse this environment on later runs).** Python 3.10 or newer, then `pip install -r <this skill>/scripts/requirements.txt` in a virtual environment. Check with `python scripts/mb.py doctor`. If Python is missing, ask the user to install it from python.org and stop.

The people using this are usually process engineers. Talk in engineering terms, run every command yourself, and never ask them to edit JSON or code.

## Workflow

Start by looking for an existing balance model for the requested unit and boundary.

- If a completed model applies and only readings have changed, go directly to step 6 with that model. The run checks the model against the export. Reuse the saved topology, tag mappings and engineering decisions.
- If an existing model has TODOs, a required tag is missing, or a plant change affects the balance, identify the affected inputs. Fix the export if it is incomplete. For model changes, resolve only the affected fields against the relevant drawing, data sheet or user input, then check again.
- If there is no applicable model, commission one in its own job folder with steps 0–4.

```
- [ ] 0. Inputs:    find the data, the tag list, the process context
- [ ] 1. Graph:     use the knowledge graph, or build one from the P&ID (bundled pid-to-kg), or write topology.json
- [ ] 2. Streams:   python scripts/mb.py streams --kg <graph>      -> confirm boundary and utilities
- [ ] 3. Draft:     python scripts/mb.py draft --kg <graph> --tags <tags> --data <history> --out model.json
- [ ] 4. Complete:  fill every TODO from the process description, data sheets or the user; record the source
- [ ] 5. Check:     python scripts/mb.py check --model model.json [--data <history>]
- [ ] 6. Run:       python scripts/mb.py run --model model.json [--data <history>] --out <job folder>/results --open
- [ ] 7. Review:    read results/supporting_files/results.json and the charts; test every finding against the physics;
                    add an engineer's note only if the review finds something the takeaways miss
- [ ] 8. Report:    answer in the fixed layout in step 8: the takeaways and actions first, then the details
```

### 0. Inputs

Ask for, or find in the folder:

- **Historian data**: CSV, Excel or Parquet, long (`tag, timestamp, value[, quality]`) or wide (one column per tag). Compressed exports are fine; the loader interpolates between stored points and never across a bad-quality sample.
- **Tag dictionary**: at least tag, description and engineering units. Units decide what each tag measures, so they matter.
- **Process context**, the more the better: a knowledge graph, a P&ID or PFD PDF, a process description, vessel data sheets, meter data sheets.
- **A period of normal operation** to use as the baseline, at least three days and ideally two weeks. Ask if it is not documented.

### 1. The graph

- **A knowledge graph is supplied** (`graph.json` or a `kg/` folder from pid-to-kg, or GraphML): use it.
- **A P&ID or PFD PDF and no graph**: build the graph with the bundled skill. Read `../pid-to-kg/SKILL.md` and follow it completely, including its QA loop, with its work directory inside this job's folder. Its scripts are in `../pid-to-kg/scripts/`. Then continue here with `<work>/kg`.
- **Neither**: write `topology.json` with the user from the tag list and process description (format in `references/input_contract.md`). Keep it to the streams that cross the balance boundary, the meters on them and the vessels with level.

### 2. Streams and the boundary

`mb.py streams` lists every material path between equipment and battery limits, with the instruments and control valves on it. Pumps are folded into the stream they move. Decide with the user:

- **Utilities** such as steam, cooling water, nitrogen and instrument air exchange heat but not material with the process. They are excluded from the balance. The draft guesses from line names; confirm each one.
- **The envelope**: by default, every process item on the drawing. Add sub-envelopes only where the streams crossing them are metered, or the balance has nothing to test.
- **Unmetered streams that cross the boundary** (vents, drains to sump, sample points, purges) need an estimate with an uncertainty from the process description, or `"free"` if nothing is known. A free stream absorbs its envelope's imbalance and removes that balance's ability to test anything. Say so to the user.

### 3–4. Draft and complete the model

`mb.py draft` writes `model.json` with every stream, the historian tag mapped to each drawing instrument, meter types and default accuracies where the drawing names the meter, inventories, and the envelope. It maps a field transmitter on the drawing (FT-201) to the tag that carries its reading in the historian (FIC-201.PV) through the signal lines and loop membership. Check every mapping in the printout.

What the draft cannot know is left as `TODO`. Fill each one and add a `"source"` note saying where the value came from:

| TODO | Where to get it |
|---|---|
| Density for a volumetric meter | An inline density tag on the same line; else a density relation from the process description or a property table, with the stream's temperature and composition tags; else a fixed value. See `references/properties.md`. Never leave a volumetric meter on a volume basis. |
| Meter accuracy | Data sheet or process description; else the defaults in `references/meter_uncertainty.md`, and say they are defaults. |
| Analyzer accuracy | Data sheet; else 1 to 2 % of reading. |
| Vessel geometry | Data sheet or process description: diameter, the volume below the level zero (heads, cones, heaters, circulation loop), or a strapping table. |
| Contents density and composition | Usually the outlet stream's, at the vessel temperature. |
| Composition of streams without an analyzer | Zero for a pure solvent or vapour stream, or a fixed value from the process description. Without a composition on every crossing stream, the component balance is skipped. |
| Baseline | A documented normal period, or ask. |

Ask the user only for what the documents do not give, in one short message.

### 5–6. Check and run

`--data` selects a historian export for this invocation. Relative override paths start at the current working directory. Without an override, the scripts use the history path saved in the model. Each run processes its full input, so use a cumulative export containing the configured normal baseline and the new samples. An external scheduler can call `mb.py run` directly for routine updates.

`mb.py check` refuses to run while a TODO remains or a tag is missing from the data. `mb.py run` clears its own earlier files from the output folder, then writes:

```
results/
├── mass_balance_report.html     the report: the one file the user opens
└── supporting_files/
    ├── results.json             everything, machine-readable (schema 1.1, references/output_format.md)
    ├── README.txt               what each supporting file is
    ├── mass_balance_report.md   the report as Markdown
    ├── chart_*.png              the charts (also embedded in the HTML)
    └── *.csv                    residuals, measured values, daily mass flows, detection statistics
```

The report opens with **Key takeaways** and **Actions**, written by the script from the results by fixed rules: the same results always give the same bullets. They are also in `results.json` as `takeaways` and `actions`. `--open` opens the report in the user's browser when the session runs on their computer; it does nothing harmful elsewhere.

Never edit `results.json` or the report by hand. If something in them is wrong, fix the model and run again.

### 7. Review before you report

Read `supporting_files/results.json` and look at the charts. Start with `takeaways`, `actions` and `findings`: one finding per incident, plus one for significant drift, each with an `id` (`mass-balance-1`, ...), `kind`, `category`, times, `severity`, `tags`, `summary`, `evidence` and `checks`. The balance-specific detail is in `baseline_closure`, `volume_vs_mass`, `reconciliation_baseline`, `incidents` and `drift`. For each item, check it against the process:

- **Baseline closure.** Is each balance's mean gap within about twice the uncertainty implied by the meter accuracies? If not, there is a standing problem even in normal operation: look at the reconciliation table. A meter with a mean normalised adjustment above about 2 disagrees with the others.
- **Volume versus mass.** If volumetric meters are involved, quote both gaps. A large volumetric gap that disappears on a mass basis is expected; it is a basis effect, not a loss.
- **Incidents.** Each has a time window, an onset estimate, a verdict, a size and evidence. The balance alone cannot separate hypotheses with the same signature: a product meter reading low looks exactly like product leaking out before the meter. The pipeline breaks the tie with valve positions (on a pumped line, a real flow change moves the control valve; a meter error does not) and with analyzers on utility streams (process material leaking into steam condensate or cooling water). Check that the tie-breaking evidence is real on the trend: open the tags in the window.
- **Drift.** A steady drift over the record usually means an instrument drifting between calibrations. Report which one fits best, but say it is a candidate for the next calibration round, not a fault.
- **Transients.** Rate changes and setpoint moves shift inventories. The balance includes level changes, so a correct transient does not alarm. If an incident lines up exactly with a setpoint change, look at the setpoint tags before believing it.
- **Things outside the balance.** A change in heat transfer, vacuum or steam demand does not open a mass balance. If the user asks about such an event, say the mass balance is not the tool and suggest a process-data analysis.

**Engineer's note.** If the review turns up something the takeaways do not say, such as an incident that lines up with a setpoint change, a finding the trends do not support, or a default value that matters, add it to the top of the report:

```
python scripts/mb.py note --results <job folder>/results "One or two plain sentences."
```

The note appears in the key takeaways, marked as an engineer's note, and in `results.json` as `engineer_notes`. Keep it to what changes the reader's conclusion or actions. Do not restate the takeaways. `--clear` removes earlier notes.

### 8. Report to the user

Always answer in this layout, so every run reads the same. Plain engineering language; take every number from `results.json`, never recompute it.

```
## Mass balance: <plant>

**Key takeaways**
<every entry of `takeaways`, as bullets, word for word, in order; then each engineer's note>

**Actions**
<every entry of `actions`, numbered, word for word, in order>

**Open the report:** <absolute path to mass_balance_report.html>

### Details
<only what the user needs beyond the takeaways, briefly: what was balanced and which values
 were defaults or assumptions; for each incident that needs more than its bullet, the
 evidence that decided it and the alternatives that could not be ruled out, citing its id
 (mass-balance-1, ...); what would make the balance more decisive (a meter, a density
 meter, an analyzer)>

These are statistical signatures in plant data. Confirm them in the field before acting.
```

Do not reword, reorder or drop the takeaways and actions: the user sees the same bullets at the top of the report. If you disagree with one, say why in an engineer's note (step 7).

## Method references

- `references/methods.md`: basis conversion, inventory, reconciliation, the global, measurement and GLR tests, the trailing reference, equivalence and tie-breaking, with sources.
- `references/input_contract.md`: data formats, `model.json` schema, `topology.json` format.
- `references/meter_uncertainty.md`: default accuracies by meter type and how to treat them.
- `references/properties.md`: density relations and how to fit one from a property table.
- `references/interpreting_results.md`: what each result means and common pitfalls.
- `references/output_format.md`: every output file and the `results.json` schema.

## Limits

- The balance tests what is metered. Unmetered streams with only an estimate weaken it; a free unmetered stream removes the test of its envelope.
- Equivalent hypotheses stay equivalent unless outside evidence (valves, utility analyzers) separates them. Say so when it does not.
- Sizes and onset times are estimates from rolling averages. Onsets are good to about a day for slow faults.
- It is a steady-state balance with inventory terms, run on hourly windows. It does not model dead time between meters, so very fast transients inside an hour are averaged out.
