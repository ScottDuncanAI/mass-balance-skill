# Output format

`mb.py run --model model.json --out <folder>` first removes its own files from an earlier run in that folder (including the 1.0 layout, where every file sat at the top), then writes:

```
<folder>/
├── mass_balance_report.html     the report: the one file people open
└── supporting_files/
    ├── README.txt
    ├── results.json
    ├── mass_balance_report.md
    ├── chart_closure.png
    ├── chart_detection.png
    ├── chart_volume_vs_mass.png     only when volumetric meters are involved
    ├── constraint_residuals_hourly.csv
    ├── measured_variables_hourly.csv
    ├── stream_mass_flows_daily.csv
    └── detection.csv
```

Other files in the folder are left alone.

| File | Contents |
|---|---|
| `mass_balance_report.html` | The report, self-contained with the charts embedded. Opens in any browser, works offline |
| `supporting_files/results.json` | Everything, machine-readable, in the format below |
| `supporting_files/README.txt` | What each supporting file is |
| `supporting_files/mass_balance_report.md` | The same report as Markdown |
| `supporting_files/chart_closure.png` | Each balance's daily residual over the record, with the allowed band and incidents shaded |
| `supporting_files/chart_detection.png` | The detection statistic against its alarm threshold |
| `supporting_files/chart_volume_vs_mass.png` | The volumetric gap against the mass gap |
| `supporting_files/constraint_residuals_hourly.csv` | Each balance's residual, hourly |
| `supporting_files/measured_variables_hourly.csv` | Every measured variable, hourly |
| `supporting_files/stream_mass_flows_daily.csv` | Each stream in kg/h, daily averages |
| `supporting_files/detection.csv` | Hourly detection statistics: global statistic, alarm state, reference and deviation per balance, GLR per hypothesis |

The CSV columns depend on the plant (one per balance, stream or hypothesis); their layout does not.

## The report

Always the same sections, in this order:

1. **Key takeaways** (the `takeaways` list, then any `engineer_notes`)
2. **Actions** (the `actions` list, numbered)
3. **Incidents**, each with its evidence and field checks, then the closure and detection charts
4. **How well the plant balances in normal operation**, with volume against mass
5. **Slow drift between calibrations**
6. **Technical details**: what was balanced, reconciled values and the global test, data quality, limits
7. **Files**: what is in `supporting_files/`

### How the takeaways and actions are written

`scripts/massbal/takeaways.py` builds them from `results.json` by fixed rules, so the same results always give the same text. They use Markdown bold and italics.

Takeaways, in order:
1. Whether the plant balances in normal operation: each balance's closure against what the meter accuracies allow, and the volume-basis gap when it is large.
2. One bullet per incident: incidents still present at the end of the data first, then real losses, unresolved incidents and instrument errors, each by onset. Each gives the instrument or vessel, the size (and its share of the reading or inflow), the dates, and for a loss whether a utility-side measurement saw it.
3. Slow drift, unless it is the same change as an incident still present at the end of the data.
4. Data problems that affect the result: frozen readings, tags with 5 % or more bad samples.
5. "No incidents" when there were none.

Actions, most urgent first, duplicates merged, at most 8:
1. Anything still present at the end of the data.
2. Real losses, strongest first: where to look for the leak.
3. Balances that do not close in normal operation, and unresolved incidents: the field checks that decide them.
4. Instrument errors that ended: confirm the instrument was checked or recalibrated.
5. Drift and standing biases: what to recalibrate. An instrument with both a step error and drift gets one action.

`engineer_notes` are added by Claude with `mb.py note` after its review, and shown in the report marked "Engineer's note".

## results.json (schema 1.1)

The structure is the same on every run. It is checked before it is written, and a run that would produce anything else fails instead.

- Every key is always present. A section with nothing in it is `[]`, `{}` or `null`, never missing.
- Times are ISO 8601 with the data's UTC offset, for example `2024-03-24T07:00:00+00:00`.
- Numbers are plain JSON. A value that cannot be computed is `null`, never `NaN`.
- Keys come in the order below.

| Key | Contents |
|---|---|
| `schema_version` | `"1.1"`. Changes only when the format changes |
| `tool` | `"mass-balance"` |
| `version` | Version of the skill's scripts |
| `plant` | Plant name from the model |
| `inputs` | The historian export, tag dictionary and model file used for this run, each with its SHA-256 checksum. When supplied, `--data` is recorded as `history` exactly as passed on the command line |
| `model` | The complete model the run used, as written. Every density, accuracy and estimate, with its `source` note |
| `summary` | Counts: `findings`, `incidents`, `by_category`, `by_kind`, `balances`, `balances_within_stated_accuracy`, `drift_significant` |
| `takeaways` | The key takeaways, as plain-language sentences (Markdown emphasis). Never empty |
| `actions` | The follow-up actions, most urgent first. Never empty |
| `engineer_notes` | Notes Claude added after reviewing the results (`mb.py note`). Usually empty |
| `findings` | One finding per incident, plus one for significant drift. Same fields as the process-data-analytics skill (below) |
| `data_quality` | `source`, `shape`, `start`, `end`, `grid`, `tags_loaded`, and per tag `bad_fraction`, `missing_fraction` and `frozen_stretches` |
| `envelopes` | Each envelope: `id`, `equipment`, `in`, `out`, `inventories` |
| `constraints` | The balances, by name |
| `baseline` | `start` and `end` of the normal period |
| `baseline_closure` | Per balance: `constraint`, `baseline_mean`, `baseline_sd`, `stated_uncertainty_1sigma`, `inflow`, `baseline_closure_pct`, `within_stated_accuracy`, `units` |
| `volume_vs_mass` | Per envelope with volumetric meters: volume and mass in and out, and both gaps in % |
| `reconciliation_baseline` | Per variable: `variable`, `description`, `measured`, `reconciled`, `sigma`, `mean_normalised_adjustment` |
| `baseline_global_test` | `mean_statistic`, `dof`, `share_of_windows_failing_at_5pct` |
| `detection` | `window`, `threshold`, `dof` |
| `incidents` | The full detail of each incident (below) |
| `drift` | Always the same keys (below) |
| `notes` | Notes from building the balance |
| `files` | The files this run wrote, relative to the output folder |

### A finding

| Field | Example | Meaning |
|---|---|---|
| `id` | `mass-balance-1` | Stable within one result. Cite it in the report |
| `kind` | `meter_bias` | `meter_bias`, `density_meter_bias`, `density_relation_error`, `analyzer_bias`, `unmetered_loss` or `calibration_drift` |
| `category` | `Instrument error` | `Instrument error`, `Material loss`, `Unresolved` (the data cannot separate two or more explanations) or `Calibration drift` |
| `unit` | `overall` | The balance envelope |
| `start`, `end`, `hours` | `2024-03-24T07:00:00+00:00` | The alarm window. The estimated onset is in `evidence` |
| `severity` | `strong` | Peak detection statistic over its threshold: 10 times or more is `strong`, 3 times or more `moderate`, otherwise `weak`. How far beyond normal, not how dangerous. `null` for drift |
| `tags` | `["FI-203", "LV-203.POS"]` | The instruments involved, including those of explanations that could not be ruled out. Can be empty for a loss to an uninstrumented route |
| `summary` | "Meter error: FI-203 ... reading low by 203 kg/h. The balances left normal from Mar 24 at 7:00 ..." | One plain-language paragraph |
| `statistic` | `{"name": "peak detection statistic (GLR)", "value": 316.6, "limit": 16.3}` | The headline number against its limit |
| `evidence` | | Onset, verdict, magnitude and units, shape, share explained, the explanations with the same signature, alternatives, the likelihood ranking, `persisting`, and `notes` with the valve and utility checks |
| `context_changes` | `[]` | Always empty here. Kept so findings match the analytics format |
| `checks` | "Check FI-203 ... against its last calibration, a clamp-on meter or a tank gauge." | Field checks that would confirm or refute it |
| `plots` | `["supporting_files/chart_closure.png", ...]` | Charts that show it, relative to the output folder |

### An incident

`id` (same as its finding), `kind`, `category`, `severity`, `start`, `end`, `onset_estimate`, `peak_statistic`, `verdict`, `explained_by_verdict`, `magnitude`, `magnitude_units`, `magnitude_text`, `shape` (`step` or `ramp`), `best_by_balance`, `indistinguishable_by_balance`, `alternatives`, `ranking` (`hypothesis`, `mean_glr`, `size`), `persisting`, `ongoing_at_end_of_data`, `hypothesis` (the verdict's hypothesis), `variable`, `stream`, `envelope`, `equipment`, `size_pct` and `size_pct_of` (`reading` or `inflow`; `null` for analyzer errors), `utility_tags_moved` with `utility_tag_descriptions`, `alternative_tags`, `tags`, `evidence` (sentences), `checks`.

### Drift

`assessed` (false when there was too little normal operation to judge), `significant`, `statistic`, `days`, `explained_by_best`, `slopes_per_day` and `change_over_record` per balance, `ranking`, `finding` and `runner_up` (sentences, `null` when not significant).

## Changing the format

1.1 added `takeaways`, `actions`, `engineer_notes`, the incident fields from `ongoing_at_end_of_data` to `alternative_tags`, and the `supporting_files/` layout. Add keys rather than rename or remove them. A rename, a removal or a change of meaning raises `schema_version`. The format is defined in `scripts/massbal/result.py`, and `tests/mass_balance/test_mass_balance.py` checks it.
