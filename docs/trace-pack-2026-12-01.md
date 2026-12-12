# Trace pack 2026-12-01

**Status:** built, passes the release gate, and frozen (2026-12-01 04:43). Fixes go into a
new version. Run 166 still shows its 2026-11-15 results until it is rebuilt.
**Not yet validated by labelling.**
**Schema:** v2, loaded by the lifecycle matcher.
**Files:** [`packs/2026-12-01.json`](../packs/2026-12-01.json), source
[`packs/sources/2026-12-01/catalogue.json`](../packs/sources/2026-12-01/catalogue.json),
[`baseline-mapping.csv`](../packs/sources/2026-12-01/baseline-mapping.csv)
**Generator:** [`scripts/build_trace_pack_2026_12_01.py`](../scripts/build_trace_pack_2026_12_01.py).
Never hand-edit the JSON.
**Why it exists:**
[`findings/2026-11-29-product-attribution-within-families.md`](findings/2026-11-29-product-attribution-within-families.md)

## What it is

`2026-11-15` with corrections only. No rule is added, removed or renamed, so every
`2026-11-15` rule ID still exists and matches the same files, apart from one split
described below. Rule IDs such as `cursor.legacy-rules` keep their names even where the
status changed; their notes say so. Reporting works as for
[`2026-11-15`](trace-pack-2026-11-15.md#reporting-with-this-pack).

## Corrections (40 rules)

The full list, rule by rule, is in the catalogue's `catalogue.corrections`.

| Correction | Rules | What changed | Why |
|---|---:|---|---|
| Rollup | 17 | `lineage.rollup_family` set to the rule's own family | The 11-15 builder copied lineage from an Aider rule, so SpecKit, Serena, Taskmaster, Rulesync and ChatGPT evidence was filed under Aider |
| Layer | 8 of those 17 | `layer: framework` | Same copy; these families are frameworks |
| Deprecated | 3 | `cursor.legacy-rules`, `cursor.baseline.file.cursorrules`, `openhands.legacy-skills` become `deprecated`, meaning `configuration` | The products still read these files and prefer a newer form ([Cursor](https://docs.cursor.com/context/rules), [OpenHands](https://docs.openhands.dev/overview/skills), checked 2026-12-01). Two rules disagreed on `.cursorrules` (legacy vs current) |
| OpenHands split | 2 | `openhands.legacy-skills` matches `skills/` and `microagents/` at any depth; `openhands.baseline.file.openhands` no longer does | One status per path; together they still cover every `.openhands/` path |
| Compatibility twins | 6 | Windsurf, Roo and Kilo baseline rules become `compatibility` | An existing rule records the same paths as `compatibility` |
| Retired families | 13 | Brokk, GPT-Engineer and Sweep baseline rules become `retired`, with current presence off in the pack | Their families and sibling rules are `retired` |

`deprecated` was already an allowed status (guide §13.2), but no rule had used it. The
matcher counts it as current, like `compatibility`. The status is dated: if a product stops
reading one of these files, a later pack moves it to `legacy`.

## Release gate

From this version, [`scripts/check_trace_pack.py`](../scripts/check_trace_pack.py) also runs
`consistency_checks`:

- every rule rolls up to its family's rollup;
- within a family, path rules that can match the same path have the same lifecycle;
- every rule of a `retired` family is `retired`.

On `2026-11-15` these checks report 39 problems: 17 rollups, 13 retired-family rules and
9 path pairs. On `2026-12-01` they report none.

## Rebuild

```powershell
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe scripts\build_trace_pack_2026_12_01.py --previous packs\sources\2026-11-15\catalogue.json --mapping-in packs\sources\2026-11-15\baseline-mapping.csv --out packs\sources\2026-12-01\catalogue.json --mapping packs\sources\2026-12-01\baseline-mapping.csv
.\.venv\Scripts\python.exe -m detect.packs build --src packs\sources\2026-12-01 --version 2026-12-01 --out packs\2026-12-01.json
.\.venv\Scripts\python.exe scripts\check_trace_pack.py --pack packs\2026-12-01.json --previous packs\2026-11-15.json --mapping packs\sources\2026-12-01\baseline-mapping.csv
```

## Effect on run 166

Run 166 was scanned with `2026-11-15`. A read-only trial rebuilt it from its stored
evidence rows under this pack. The panel changes as follows:

| Panel | 2026-11-15 | 2026-12-01 |
|---|---:|---:|
| Ever observed (cards) | 29,871 | 29,888 |
| Currently configured | 14,123 | 14,140 |
| Historical activity | 243 | 104 |
| Legacy marker | 223 | 84 |
| Repos with `family_id = 'aider'` | 429 | 48 |

Everything else is unchanged. The plan for writing that rebuild as a new run is in the
findings note.
