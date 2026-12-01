# Mass Balance from Historian Data

By Scott Duncan. Reach me on [LinkedIn](https://www.linkedin.com/in/s-r-duncan/) or at [scottduncanai.com](https://scottduncanai.com/).

**Find out whether your plant's balances close, and if they don't, whether a meter is wrong or material is really going missing.**

`mass-balance` is a [Claude skill](https://code.claude.com/docs/en/skills) that performs a mass balance on a process unit from its historian data and its process context. Give it a historian export, the tag list and a P&ID or PFD, and it:

- **Puts every stream on a mass basis.** Volumetric meters are converted using an inline density meter, a density relation in temperature and composition, or a fixed value. Level changes in vessels are counted as inventory.
- **Closes the total and component balances**, and compares the gap with what the meters' stated accuracies allow.
- **Reconciles the measurements** by weighted least squares and runs the standard gross error tests.
- **Watches the balances over time.** When a balance shifts, it reports when, by how much, and the most likely explanation: a flowmeter, density meter or analyzer error, or a real loss of material.
- **Separates a meter error from a real loss** using evidence a balance alone cannot provide: whether the control valve moved with the meter, and whether a utility-side analyzer (condensate pH or conductivity, for example) saw the material arrive.
- **Reports slow calibration drift separately**, as a list of meters to check.

**The pid-to-kg skill comes with it.** During first-time setup, the mass balance skill can use an existing graph or build one from a P&ID or PFD PDF with the bundled [pid-to-kg](https://github.com/ScottDuncanAI/PID-to-Knowledge-Graph) skill.

## Run again with a saved model

If a completed `model.json` covers the unit and balance boundary, reuse it. It already holds the stream definitions, historian tag mappings and engineering assumptions. New samples go straight through the Python calculation. An external scheduler can run the same command without Claude.

From the repository root, with the Python dependencies installed, this command runs the balance for a new export:

```bash
python skills/mass-balance/scripts/mb.py run --model plant/model.json --data exports/history.parquet --out results
```

The export must include the model's known normal baseline as well as the new samples. Each run processes the full export. `--data` is relative to the current working directory or can be absolute. Omit it to use the history path saved in the model. If the boundary, instrumentation or engineering assumptions change, update the affected parts of the model before running again.

## First-time setup

No programming is needed. You need [Claude Code](https://code.claude.com/docs/en/overview) (the desktop app or the terminal version) and [Python](https://www.python.org/downloads/) 3.10 or newer (3.12 is the best choice).

**1. Download the skills.** On this page, click the green **Code** button, then **Download ZIP**. Unzip the file.

**2. Install them.** In the unzipped folder, open `skills` and copy **both** folders, `mass-balance` and `pid-to-kg`, into your personal Claude skills folder:

| System | Skills folder |
|---|---|
| Windows | `C:\Users\<your user name>\.claude\skills\` |
| macOS | `/Users/<your user name>/.claude/skills/` |

If the `skills` folder doesn't exist yet, create it. The `.claude` folder is hidden by default: in Windows File Explorer use **View → Show → Hidden items**, and in macOS Finder press **Cmd + Shift + .** to show it.

**3. Put your files in a project folder.**
- A historian export: CSV, Excel or Parquet, long (`tag, timestamp, value`) or wide (one column per tag).
- The tag list, with descriptions and engineering units.
- The P&ID or PFD as a PDF, or a knowledge graph you already have.
- Anything else that helps: a process description, vessel and meter data sheets, densities.

Open that folder in Claude Code. In the desktop app, start a new Code session and choose the folder.

No data at hand? The [worked example](examples/e-301-caustic-evaporator/) has a complete set to try.

**4. Ask Claude for the balance.** For example:

> Do a mass balance on the evaporator. The first two weeks were normal operation.

The skill loads by itself. Claude installs the Python packages it needs the first time, and asks permission before running commands. It shows you the decisions that matter and asks you to confirm them:
- which streams cross the boundary;
- which lines are utilities;
- what to assume for an unmetered vent;
- where each density and meter accuracy came from.

**5. Open the report.** Claude opens `results/mass_balance_report.html` in your browser when it finishes; it is the only file at the top of the `results` folder. The first section is the key takeaways and a numbered list of actions. Incidents, closure, drift and the technical details follow. Everything else (data tables, charts, `results.json`) is in `results/supporting_files/` for anyone who wants the numbers.

## How it works

![How the skill works: P&ID and historian export in, Claude builds the graph and the balance model, scripts balance and reconcile, report out](docs/how-it-works.svg)

**Claude does the reading and the engineering judgement; tested Python scripts do the arithmetic.** Reading a drawing and deciding what crosses a balance boundary need judgement. Unit conversion, reconciliation and statistical tests have to come out the same every time.

### 1. Process context

The skill needs to know which streams enter and leave, which meter sits on which stream, and which vessels hold inventory. It gets this from one of three places:
- a knowledge graph from pid-to-kg, or a GraphML file;
- a P&ID or PFD PDF, which it converts with the bundled pid-to-kg skill, including that skill's QA loop;
- a short `topology.json` written with you from the tag list, when there is no drawing.

From the graph, the skill drafts a balance model. It traces every material path between battery limits and folds pumps into the streams they move. Each instrument on the drawing is matched to the historian tag that carries its reading: FT-201 on the drawing becomes `FIC-201.PV` in the historian, through the signal lines and loop membership. Lines that look like utilities (steam, cooling water, nitrogen) are flagged for you to confirm.

### 2. The balance model

Claude completes the model from the process description and data sheets, and records the source of every value:
- the meter type and stated accuracy of each flowmeter;
- how each volumetric stream gets its density;
- vessel geometry, so that level becomes volume and then mass;
- the composition of each stream;
- an estimate, with an uncertainty, for anything that crosses the boundary unmetered.

A check step refuses to run until nothing is left undecided.

### 3. Balance, reconcile, detect

| Step | What it does |
|---|---|
| Mass basis | Every stream to kg/h. Component flows from analyzers. Inventory change from level, geometry and density. |
| Balances | Total mass and each component, for every envelope, plus a consistency check wherever a density meter and a density relation both exist. |
| Closure against accuracy | The gap in normal operation, compared with what the stated meter accuracies allow. Stated accuracy is taken as 2 sigma. |
| Volume versus mass | The same meters added up as volumes, to show why a volumetric balance does not close. |
| Reconciliation | Weighted least squares by successive linearisation, with the global test and the measurement test. |
| Detection | Hourly balance residuals against a trailing reference that follows slow drift. Alarms use a 24-hour window, hysteresis and a minimum duration. |
| Explanation | Generalised likelihood ratio (GLR) tests rank every meter bias and every unmetered loss. Where the balances cannot tell two explanations apart, valve positions and utility-side analyzers decide. |
| Drift | Slow trends in normal operation are attributed to the meter most likely responsible and reported as calibration priorities. |

### 4. The output

One file to open, everything else tucked away:

```
results/
├── mass_balance_report.html     open this
└── supporting_files/            the numbers behind it, for Excel or other tools
    ├── results.json
    ├── README.txt               what each file is
    ├── mass_balance_report.md
    ├── chart_closure.png, chart_detection.png, chart_volume_vs_mass.png
    └── residuals, measured values, daily mass flows and detection statistics as CSV
```

The report is self-contained, with the charts embedded, so it opens in any browser and can be emailed. It always has the same sections, in the same order:

1. **Key takeaways:** whether the plant balances in normal operation, each real loss and instrument error in plain words with its dates and size, slow drift, and data problems. Anything still happening at the end of the data is flagged.
2. **Actions:** a numbered list, most urgent first: leaks to look for, instruments to check or recalibrate.
3. **Incidents:** each one in detail, with the evidence that decided it, the alternatives, the field checks and the charts.
4. **How well the plant balances in normal operation,** including volume against mass.
5. **Slow drift between calibrations.**
6. **Technical details:** what was balanced, the reconciliation table, statistical tests, data quality and limits.
7. **Files:** what is in `supporting_files/`.

The takeaways and actions are written by the script from the results by fixed rules, so the same data always gives the same summary. Claude copies them word for word into its answer. If its review finds something they miss, it adds a clearly marked engineer's note to the report.

**`results.json` has a fixed, validated format** (schema 1.1):
- Every key is always present, with `null` or an empty list when there is nothing to report.
- Times are ISO 8601, numbers are plain JSON, and a run that would break the format fails instead.
- It holds the takeaways and actions, the complete balance model the run used, and checksums of the data and model files, so you can tell exactly why two runs differ.
- Each incident and drift result is also a **finding** with an id (`mass-balance-1`, ...), kind, category, times, severity, tags, a plain-language summary, evidence and field checks. These are the same fields the [process-data-analytics](https://github.com/ScottDuncanAI/process-data-analytics) skill uses, so one reader handles both.

The full format is in [`references/output_format.md`](skills/mass-balance/references/output_format.md). See the [E-301 example report](examples/e-301-caustic-evaporator/results/supporting_files/mass_balance_report.md) (the Markdown copy, which GitHub displays; download the folder to open the HTML).

## Tested on a simulated evaporator

The [worked example](examples/e-301-caustic-evaporator/) is a single-effect vacuum evaporator, E-301, that concentrates caustic soda from 32 to 50 wt%. The dataset comes from [HistorianSim](https://github.com/ScottDuncanAI/HistorianSim): 90 days of 10-second historian data with nine faults hidden in it, plus an answer key the skill never sees.

It makes a good test because the easy approach fails:
- the feed and condensate meters are volumetric and the product meter is a Coriolis, so a volumetric balance misses by about 3.5 % even when nothing is wrong;
- density changes from 1,320 to 1,500 kg/m3 across the unit;
- a small unmetered vent leaves through the vacuum package;
- some faults move the balance, and others (heater fouling, cooling water problems, valve stiction, a weaker feed) change the process without changing what enters or leaves.

The chain ran from the PDF of the PFD to a knowledge graph to the balance with no manual mapping. Results are in [DEMO.md](DEMO.md), including the runs on datasets the skill was not developed on.

## Limitations

- **It balances what is metered.** An unmetered stream needs an estimate. A stream left free absorbs its envelope's imbalance, so that balance can no longer test anything.
- **The balance can locate a loss to a vessel, not to an item.** "Liquid is leaving E-301" is as far as the data goes. Which drain or seal is passing needs a walk-down.
- **Some explanations look the same to a balance.** A meter reading low and a real loss downstream of it give the same imbalance. The skill uses valve positions and utility analyzers to separate them. When neither is available, it says the explanations are equally consistent and lists them.
- **Steady or slowly varying operation.** Hourly windows suit continuous units. Batch operations and frequent start-ups need batch-by-batch balances, which this version does not do.
- **Densities and accuracies come from you.** The defaults by meter type are reasonable, but the data sheet always wins.
- **Simulated validation.** The test datasets are simulated, with realistic instruments, noise, historian compression and control. Real plants have problems a simulator does not.

**Engineering review required.** The balance model and every finding should be reviewed by a qualified engineer before being used for accounting, custody transfer, environmental reporting, operations or safety decisions.

## Repository layout

```
skills/mass-balance/      the mass balance skill: SKILL.md, references, scripts
skills/pid-to-kg/         bundled copy of pid-to-kg (see VENDORED.md)
examples/                 E-301 worked example: PFD, knowledge graph, data, model, results
tests/                    tests for both skills
tools/sync_pid_to_kg.py   refreshes the bundled pid-to-kg from its own repo
docs/                     diagram and notes
```

For developers: `pip install -e ".[dev]"`, then `pytest`. The bundled pid-to-kg is never edited here. Changes go into its own repo and come across with `python tools/sync_pid_to_kg.py`.

## License

MIT. See [LICENSE](LICENSE). The bundled pid-to-kg is also MIT; its DEXPI reference files keep their own CC BY 4.0 notice.
