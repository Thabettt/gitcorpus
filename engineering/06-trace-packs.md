# 06 — Trace packs: the frozen rulebook

[← index](README.md) · [← 05 Corpora & imports](05-corpora-and-imports.md) · [07 API detection →](07-api-detection.md)

A detection run applies exactly one **trace pack**: a frozen, versioned set of rules that say what a coding agent's fingerprint looks like in a repository's files, identities, branches, labels, refs, PRs and issues. Every evidence row stores the pack version it was matched under. This file covers the pack model, the two schemas, the matching semantics each rule type gets, and pack `2026-11-15` — the one run #166 used — including the builder bugs found in it afterwards.

Code: `detect/packs.py` (model, build, validate, freeze), `detect/attribution.py` (matchers, lifecycle → evidence flags), `detect/structured.py` (file/workflow predicates), `detect/content_attribution.py` (v1 `AGENTS.md` classifier). Docs: `docs/trace-packs.md`, `docs/lifecycle-trace-pack.md`, `docs/trace-pack-2026-11-14-guide.md`, `docs/trace-pack-2026-11-15.md`, `docs/trace-pack-2026-12-01.md`, `docs/findings/2026-11-29-product-attribution-within-families.md`.

---

## 6.1 Three invariants: independent, immutable, self-describing

1. **Independent.** Each pack owns `packs/sources/<version>/` and nothing else. `build_pack_from_dir` refuses a source directory whose name is a different `YYYY-MM-DD` than the requested version, and refuses a directory that mixes v1 CSVs (`tools.csv`) with a v2 `catalogue.json` (`packs.py:660-676`). No rule is inherited from, merged with, or shared with another pack at run time — a later pack's fix is never applied to an earlier pack's evidence.
2. **Immutable.** Two guards:
   - `write_pack_file` (`packs.py:846`): if `packs/<version>.json` already exists with different content → `PackConflict("... use a new version")`; identical content is a no-op returning the digest.
   - `freeze_pack` (`packs.py:889`): if a `trace_packs` row for the version exists, the stored pack is re-materialised and compared with the new one; any difference → `PackConflict("already frozen with different content")`. For v1 the comparison drops `agents` because "v1 agents were never persisted; preserving that behavior keeps old frozen rows and old run rendering byte-compatible."
   The consequence shows up everywhere: `2026-11-15` has known bugs, so the fix is `2026-12-01`, not a patch.
3. **Self-describing.** `pack_digest` = SHA-256 of the canonical JSON document. The CLI prints it on build: `python -m detect.packs build --src packs/sources/<v> --version <v> --out packs/<v>.json` → `wrote ... sha256=...`; `python -m detect.packs freeze --pack packs/<v>.json` inserts the row. A v2 row stores the full document in `trace_packs.document`; v1 rows store the flat lists in the v1 columns.

At run time `load_frozen(engine, version)` reads only the database row — the JSON file in the repo is the build artifact, the DB row is what a run trusts.

## 6.2 The five packs

| Pack | Schema | Frozen (`trace_packs.frozen_at`) | Source | Selectable roster | Channels (`Pack.channels()`) | Rules / rejections |
|---|---|---|---|---:|---|---|
| `2026-10-14` | v1 | 2026-10-14 01:51 | none kept; frozen artifact only | 62 | file, author, branch, label, bot, commit_trailer, pr_metadata, issue | 79 author · 93 file · 20 branch · 4 label · 84 bot patterns |
| `2026-10-19` | v1 | 2026-10-19 01:39 | `packs/sources/2026-10-19/` (6 CSVs) | 62 | same 8 | same, but dots in author email patterns escaped (`.` no longer matches any character) |
| `2026-11-14` | v2 | 2026-11-14 06:55 | `catalogue.json` | 86 | file, author, branch, **hidden_ref**, label, bot, commit_trailer, pr_metadata (**no issue**) | 200 / 105 |
| **`2026-11-15`** | v2 | **2026-11-15 02:04** | generated `catalogue.json` | **91** | **all 9** | **521 / 107** |
| `2026-12-01` | v2 | 2026-12-01 04:43 | generated `catalogue.json` | 91 | all 9 | 521 / 107 (40 corrected) |

(Counts computed by loading each `packs/<version>.json` through `load_pack_file`.)

**Provenance.** The v1 set is the heuristic table of Robbes, Matricon, Degueule, Hora & Zacchiroli, *Promises, Perils, and (Timely) Heuristics for Mining Coding Agent Activity* (MSR '26, arXiv 2601.18345, Table 1 / §4), as used in *Agentic Much?* (arXiv 2601.18341 §4.1.2: 79 author, 93 file, 20 branch, 4 label heuristics for 63 agents, plus bot patterns). The papers exclude `CONVENTIONS.md` (Aider) as too noisy — hence `DEFAULT_EXCLUSIONS = ("CONVENTIONS.md",)`. `tools.csv` names 63 tools, but the v1 roster follows the *patterns*, not that list: a few pattern names are missing from `tools.csv` (`Abacus`, `Amazon Q`, `Kimi Code`, and the typo `Verd`, kept because frozen packs never change) and a few tools have no pattern (`CopilotSwe`, `AmazonQ`, `Phoenix`, `Zed`, `Azad`) → 62 selectable names (`docs/trace-packs.md`). `2026-11-14` is the project's own re-audit (lifecycle, lineage, semantics, 31 new active families). `2026-11-15` = `2026-11-14` + every paper heuristic `2026-11-14` lacked + 28 "extended" rules.

## 6.3 Schema v1: flat regexes (`attribution.build_channel_regex`)

A v1 pack is five pattern lists of `Pattern(pattern, agent)` read from `authors.csv / files.csv / branches.csv / labels.csv / bots.csv` (columns `pattern`, `subtype`), plus `tools.csv` (`name`, `url`). `Generic` (`https://agents.md`) is always added to `agents`. `generic_weights` defaults to `{"AGENTS.md": 0.3}`.

Matchers are compiled once per `(pack.version, hash(content), agent selection)` and cached in `_MATCHER_CACHE`:

- **One alternation regex per channel** with a named group per agent (`(?P<Claude_Code>...|...)|(?P<Cursor>...)`), names sanitised with `\W+ → _`, so a single `finditer` attributes every match via `match.lastgroup`.
- **File patterns**: an unescaped `.` is escaped (`AGENTS.md` must not match `AGENTSxmd`); every pattern not already anchored gets `(?:^|/)` so it matches a path *segment* at any depth, never a substring of a directory name. Paths whose leaf or full path is in `exclusions` are skipped.
- **Authors** are split into identity matchers (`_build_identity`):
  - **Ambiguous single words** — `AMBIGUOUS = {aider, claude, copilot, cline, junie, cursor, coderabbit, chatgpt, roomote, codex}` (`attribution.py:25`) — match a login only *exactly* (after stripping `[bot]`/`-bot` and lowercasing), and match a person's name only when **corroborated** by an email/login hit for the same agent or a multi-token name pattern. A human named "Claude" or a project with a "Cursor" class must not become an agent user.
  - Patterns containing `@` → email matchers (searched in the email). A GitHub noreply address `12345+login@users.noreply.github.com` is reduced to `login` and run through the login matchers too.
  - Multi-token patterns (space, tab, or `-`) → boundary-wrapped substring matching on logins and names; single tokens → `fullmatch` on the normalised login.
  - The boundary is `(?<![A-Za-z0-9_-])(?:...)(?![A-Za-z0-9_-])`.
- **Commit messages (v1 trailer matching, `match_commit_messages`)**: only "trailer-like" lines are scanned — lines matching `co-authored-by|authored-by|author|committer|signed-off-by|assisted-by|co-developed-by|developed-by|generated-by|written-by|ai-assisted:` or a footer `^(generated|created|written|made|built|assisted|co-authored|authored|powered|developed) … (with|by|using)` (40 chars of slack), optionally prefixed by bullets, `>` quoting or an emoji; plus, *after the last blank line*, any `Token: value` line whose token is not prose (`note, warning, fix, fixes, todo, example, update, changes`) — those get only the *distinctive* (non-ambiguous) author patterns. If no trailer matched an email, the whole message is searched with email patterns. One hit per `(commit, agent)`; snippets are 100 chars with emails redacted to `<email>` (`_snippet` → `redact_span`, which first widens an address the excerpt's edge cuts through, so a partial `jdoe@examp` can't survive; [15](15-known-defects.md) D-21).
- **Noise commits** (`is_noise_commit`, first line only): `^Merge `, `^Revert `, `^chore(...)?: (bump|release|version)\b`, a bare version `^v?\d+\.\d+\.\d+$`, or `[skip ci]`. Excluded from identity/trailer matching and from the commit-ratio denominator — merges and release bumps say nothing about who wrote code.
- **The hard-coded Codex marker**: a v1 PR body containing `https://chatgpt.com/codex/tasks` → `Codex` `pr_metadata` hit (`CODEX_PR_BODY_MARKER`). In v2 packs this is superseded by a scoped body rule.

## 6.4 Schema v2: families, rules, rejections

A v2 pack is a catalogue document: `families`, `rules`, `rejections`, `generic_weights`, `exclusions`, `catalogue` (declared counts and build metadata), `content_byte_limit` (default 131,072), `content_candidate_limit` (default 64).

**Families** (`Family`): `id`, `name`, `url`, `category ∈ {active, legacy-only, watch, adjacent, excluded, pseudo, negative-control, ambiguous}`, `status`, `kind`, `aliases`, `predecessors`, `successors`, `variants`, `rollup_family`, `cohort`, `matcher_generation`, `note`. All v2 packs define the same **108 families**: 78 active · 6 legacy-only · 12 adjacent · 5 watch · 4 excluded · 1 pseudo (`Generic`) · 1 negative-control (Ghostty) · 1 ambiguous (Qodo / PR-Agent).

**Rules** (`Pattern`, still constructed positionally as `(pattern, agent)` first "so every v1 caller and frozen pack keeps loading unchanged"):

| Field | Meaning |
|---|---|
| `id` | stable rule id, unique across rules + rejections (e.g. `cursor.legacy-rules`, `codex.branch`) |
| `family_id`, `family_name`, `rollup_family` | owning family; `canonical_family_id = rollup_family or family_id` is what evidence stores as `family_id` |
| `channel` | one of 18 rule channels (below) |
| `forge` | `any` / `github` / `gitlab` / `git` …; `_forge_matches`: `any` or exact, and `git` rules also run on `local` |
| `observed_as`, `variant` | the surface/predecessor/product label of what matched |
| `lifecycle` + `valid_from` / `valid_until` / uncertainty | `current, deprecated, legacy, retired, compatibility, optional, recovery-only, anomalous, unsafe/rejected` |
| `default_state` | `default-on`, `opt-in`, `recovery-only`, `configurable` |
| `confidence.class` → `evidence_strength` | `strong`, `corroborating`, `composite-only` |
| `confidence.collision_risk` | `low`, `medium`, `high` |
| `semantics` | `evidence` (configuration, activity, authorship, generated_code, review_participation, orchestration, historical_lineage, recovery_checkpoint, ambiguous_lineage, rejected_noise), `layer`, `role`, and seven `counts_as_*` booleans |
| `match` | the predicate (regex, path spec, fields, token/value/email/line regexes, login/body regex, identity, content, allOf/anyOf/relationship …) |
| `provenance` | `source_url` / repository@commit:path, `cohort`, `baseline_patterns`, `validation` |
| `enabled`, `disposition` | `positive` vs rejection; disabled rules never match |

**Rule channels → detection channels** (`V2_CHANNEL_SOURCES`):

| Detection channel | Fed by rule channels |
|---|---|
| `file` | `file`, `workflow` |
| `author` | `author`, `committer` |
| `commit_trailer` | `co_author`, `custom_trailer` |
| `branch` | `branch` |
| `hidden_ref` | `hidden_ref` |
| `label` | `label` |
| `bot` | `bot` |
| `pr_metadata` | `pr_author`, `pr_reviewer`, `pr_commenter`, `merge_request`, `service_account` |
| `issue` | `issue_author`, `issue_assignee`, `issue_commenter`, `service_account` |

`Pack.channels()` offers a detection channel only if an enabled positive rule feeds it — with one exception: `bot` also counts *rejection* rules, because bot rules exist to classify CI/release noise and keep it out of the ratio denominator. `OPT_IN_CHANNELS = {hidden_ref}` start unchecked ("cost extra requests per repository"). That is why `2026-11-14` offers no `issue` (no issue-participant rules) and why run #166 (`2026-11-15`, `hidden_ref` off by default) ran 8 channels.

**Roster semantics.** `roster()` = every family owning ≥1 enabled positive rule (v1: every pattern agent + `Generic`). "Selecting the whole roster is equivalent to selecting nothing": the console stores *Select all* as `agents: null`, so an explicit select-all can never silently drop, e.g., a legacy-only family's historical rules. `_rule_selected` also always keeps non-positive (rejection) rules regardless of selection.

**`validate_pack`** (run on every build and every load of a v2 document): unique family ids and names; known categories; every rule has a unique stable id, a known channel, lifecycle and semantics; positive rules point at known families; `rollup_family` is a known family; `valid_from <= valid_until`; **no duplicate positive rule signature** (`[family_id, channel, forge, match, pattern]`); and the catalogue's declared counts (`normalized_incumbents`, `additions`, `current_matcher_detectable`, `v2_activated`, `active_total`) must equal the computed ones — a catalogue cannot lie about itself.

## 6.5 From a matched rule to an evidence row (`attribution.hit_from_rule`)

Every v2 match goes through one function, which turns rule metadata into the stored evidence flags:

```
if observed_at is outside [valid_from, valid_until]  → no hit
   (date-only valid_until is inclusive through 23:59:59.999999 of that day;
    unknown observed_at → treated as inside)
historical = lifecycle ∈ {legacy, retired}
current    = lifecycle ∈ {current, deprecated, compatibility, optional, recovery-only}
positive   = disposition == "positive" and lifecycle != "unsafe/rejected"
metrics    = rule.semantics.metric_eligibility()          # 7 booleans
if historical:                metrics.current_presence = metrics.current_commit_ratio = False
if lifecycle ∈ {recovery-only, anomalous}: metrics.current_commit_ratio = False
if not positive:              all metrics False; current = False
note = rule.note, except historical file/workflow hits with no date →
       "Legacy marker present; current use unknown"
agent = display_name or observed_as or "Rejected/noise"
```

Decisions worth naming:

- **The matcher, not the pack, enforces history.** Baseline rules for legacy-only families (Sweep, GPT-Engineer, Brokk) declare `counts_as_current_presence: true` in `2026-11-15`; `hit_from_rule` forces it false for any `legacy`/`retired` rule, and run #166's stored rows confirm it (product-attribution note, "Not a bug (correction)").
- **`deprecated` counts as current.** "The product still recognizes the fingerprint, but a newer form is preferred" (guide §13.2) — used first in `2026-12-01` for `.cursorrules` and OpenHands `skills/`/`microagents/`.
- **Rejections are stored, not dropped.** A rejection-rule match becomes a hit with `is_positive = False`, all metrics false and no family — in run #166 every such row has `agent = "Rejected/noise"`, `family_id` NULL. These go to `rejected_noise` in the repo document and are excluded from facets and summary counts. In run #166, **81,244 rows** are `unsafe/rejected` / `rejected_noise` — exactly the `bot` channel's 81,244 rows.
- **The exact note string is load-bearing.** The analysis panel's legacy-marker box looks for the literal "Legacy marker present; current use unknown"; `2026-12-01` had to remove that note from the three rules it re-labelled `deprecated`.

`Hit.storage_fields()` maps one-to-one onto the `detection_evidence` columns ([01 §1.6](01-runtime-substrate.md)). `dedupe_hits` keys on `json.dumps([agent, channel, rule_id, evidence], sort_keys=True)` — two rules matching the same file are two rows (a known source of row-count inflation across pack versions; e.g. 454 run-#166 repos have two Copilot-instructions rows).

## 6.6 v2 matching semantics per rule channel (`attribution.py`)

| Rule channel(s) | Input | Match semantics |
|---|---|---|
| `author`, `committer` | person entries `{login, name, email, commit, role, observed_at}` from the history window | Only rules whose channel equals the entry's role. Either `match.fields` (every listed field must `fullmatch` its regex, case-insensitive; evidence `field = "name+email"`) or a single `match.field` (default `email` if the pattern has `@`, else `login`) with `mode` `search` (default) or `fullmatch`. Optional `not_name_regex` vetoes (e.g. a name that marks a human). Evidence `{login, commit, field}` — **never the email** (redaction contract). Role stored as `commit_author`/`commit_committer`. |
| `co_author`, `custom_trailer` | commit messages | `parse_structured_trailers` reads **only the final trailer block**: walking up from the last non-blank line while lines look like `Token: value`, and accepting the block only if it is the whole message or preceded by a blank line — "This rejects `Herder-Session:` embedded in an ordinary paragraph". Values of the form `Name <email>` are split. A rule matches a trailer on any declared combination of `token` (case-insensitive), `value`, `value_regex`, `name`, `email` (fullmatch, case-insensitive), `line_regex`; or, if no trailer matched, a `footer_regex` fullmatch against footer-like lines (the "Generated with Claude Code" style). One hit per `(commit, rule)`. Evidence carries `trailer_token`, `trailer_value` (300 chars), `line_number`, `co_author_name`/`co_author_email` — for co-author *agent* identities (e.g. `noreply@anthropic.com`) the email is a product address, not a person's. |
| `branch` | PR head branches (API) or merge-commit / PR-ref branch names (git) | `regex` search, **case-sensitive by default** (`match.case_sensitive` defaults to true; branch prefixes like `copilot/` are case-exact). Evidence `{branch, match, pr?}`, role `pr_head` / `branch_head`. |
| `label` | PR labels | `regex` search; evidence `{label, match}` re-keyed with `pr` by `match_pr_metadata`; role `workflow_label`. |
| `bot` | author **and** committer entries of every window commit (including noise commits) | `regex` search on `match.field` (default `login`). In `2026-11-15` all bot rules are rejections → rows are `rejected_noise`; their commit oids leave the ratio denominator. |
| `pr_author`, `service_account` | PR author logins | `login_regex` / `regex` **fullmatch**, case-insensitive. Known limit: GraphQL drops the `[bot]` suffix, so `claude` as a PR author is `corroborating` (a human account named `claude` could collide). |
| `pr_author`, `pr_reviewer`, `pr_commenter`, `service_account` with `body_regex`/`body_contains` | PR body text | regex search or substring; evidence snippet is the rule's own pattern (100 chars), not the body. |
| `issue_*`, `pr_commenter`, `pr_reviewer`, `service_account` | issue/PR participants with role | role → rule channel map; login fullmatch; optional `body_regex` on the comment body. `pr_*` roles emit on `pr_metadata`, issue roles on `issue`. |
| `hidden_ref` | refs under declared namespaces (`refs/dsh-superagent/`, `refs/herder/`, `refs/hermes/`, `refs/notes/`, `refs/openclaw/` in `2026-11-15`) | `regex` **fullmatch** on the ref name; optional `identity {role, name, email}` checked against the tip commit — "Synthetic identities are evaluated only with their owning ref; ordinary `herder@localhost` is never authorship." |
| `file`, `workflow` | tree paths, `.gitignore` lines, fetched contents | structured predicates (6.7) |

`requires_comment_bodies` is true only if some `pr_commenter`/`issue_commenter`/`pr_reviewer` rule has `match.body` or `match.text`. For `2026-11-15` it is **false**, so run #166's PR and issue queries never fetched comment bodies (the `@include(if: $commentBodies)` directive stayed off — cheaper queries).

## 6.7 Structured file predicates (`detect/structured.py`)

Schema-v2 file and workflow rules are not regexes over paths; they are small predicate trees, evaluated in two passes (paths first, contents only for candidates).

**Path semantics** (`path_matches`, "explicit, repository-relative"):

- Spec keys: `equals` (literal), `regex`, `kind` (`file`/`directory`), `root` (no `/` allowed), `descendants`, `exact_leaf`, `case_sensitive` (default **true**).
- "A directory never matches descendants unless `descendants` is true, and root anchoring never appears implicitly." A directory rule with `descendants` matches a file if any ancestor directory fullmatches the regex — trees list files only, so directories are inferred from paths.
- Regexes longer than `_MAX_REGEX_LENGTH = 2000` raise (catastrophic-pattern guard).

**Condition trees**: `allOf` / `anyOf` with optional `minMatches`; `relationship` (`same_stem`: two files in one directory sharing a stem with given suffixes; `same_tree`: a set of paths all present); and leaves with a `path` spec and optional `content`.

**Content predicates** (`_content_result`): `content.format ∈ {json, yaml (safe_load), toml (tomllib), text}`; `content.max_bytes` capped by the pack's `content_byte_limit`; `predicates` of type `path` (`$.a.b` lookups with `exists`, `equals`, `starts_with`, `contains`, `regex` + `mode`), `text`, `workflow_uses` / `container_image` (recursive search for every `uses:` / `image:` value, equals or regex fullmatch); `mode` `all` (default) or `any`, or explicit `minMatches`. Failures are recorded as `PredicateDiagnostic(rule_id, path, kind ∈ {parse_failure, predicate_failure}, note)` — fetch, parse and predicate failures are kept distinct (lifecycle contract).

**Which files get read** (`content_candidates`): for each file/workflow rule that has any content condition, every path matching that condition's path spec; sorted and capped at `content_candidate_limit` (64), with a flag when the cap cut the list (→ channel `partial`). **`targeted_only`** (API fast mode) admits only conditions that name one specific file — `equals`, `exact_leaf`, or `root` (`is_targeted_path`) — and skips broad ones like `.github/workflows/*.yml` or `**/compose*.yml` "that match many ordinary files in most repositories, so reading them costs one API call per file."

**Truncated trees** (`declared_literal_paths`): only paths a rule declares exactly — `equals`, or a `^…$` regex with no operators left after unescaping `\.`/`\-` (with `ya?ml` expanded to both `yaml` and `yml`) — are safe to probe one by one through the Contents API.

**Ambiguity resolution**: a matched rule with `match.resolves_ambiguity = G` removes every other match whose `match.ambiguous_group == G` (e.g. a Qodo-specific file resolves the Qodo / PR-Agent ambiguity).

**Evidence shape**: `{"source": ..., "path": p}` for one evidence path, but **`{"source": ..., "paths": [...]}` when a rule matched through several** (relationship and multi-clause `allOf` rules). That plural form is the root of run #166's 20 `KeyError: 'path'` failures ([07 §7.4](07-api-detection.md), [15](15-known-defects.md) D-1, fixed in PR #6; the 20 repos were rescanned as run #175).

## 6.8 The v1 `AGENTS.md` content classifier (`detect/content_attribution.py`)

Applies only to schema-v1 packs (`channels.py:393` gates it on `schema_version < 2`); run #166 produced no `content` rows. Precision-first by design, from a 100-file sample (`docs/findings/2026-11-11-agents-md-content-sample-100.md`): 42% of `AGENTS.md` files name no product; bare mentions agree with detection only 12–98% of the time ("`Cursor` in 'move the cursor'"); only files with an explicit *addressee* carry signal.

- Per-agent token sets (`_AGENT_TOKENS`, 47 products) stricter than pack patterns; bare ambiguous words count only inside an address cue.
- A title cue: one of the first 10 lines that is a `#`/`##` heading; `CLAUDE.md`/`GEMINI.md` in the title is the strongest signal ("a copy/symlink of that file").
- Eight body cues: `you are …`, `read/loaded/consumed/used by …`, `written/made/intended/designed for …`, `instructions/rules/guidelines… for …`, `this file … is for …`, `X-specific`, `when using …`, `X reads this file`. A cue is dropped if a negation (`not`, `never`, `no longer`, `don't`, …) precedes it within 30 chars, or if the captured window lists several agents or a multi-marker (`such as`, `e.g.`, `including`, `any other`, `both`, …).
- `Cursor` is dropped when cursor-as-noun noise is present (`mouse`, `caret`, `cursor position`, `cursor.rs`, …).
- **Exactly one addressed agent → attribution; otherwise none.** Version `agents-md-v1`, input capped at `MAX_CONTENT_BYTES = 200_000`.
- **Snippets are redacted** before they become evidence: the title snippet through `redact_emails`, cue windows through `redact_span` (cue windows stop at the first `.`, so an address could otherwise be cut to `jdoe@example`). Classification itself is unchanged ([15](15-known-defects.md) D-21, PR #7). In the repo document, content agents are used only as a fallback when no direct evidence names an agent ([07 §7.7](07-api-detection.md)).

## 6.9 Pack `2026-11-15` in numbers

Built by `scripts/build_trace_pack_2026_11_15.py --baseline packs/sources/2026-10-19 --previous packs/sources/2026-11-14/catalogue.json`, frozen 2026-11-15 02:04, never hand-edited ("change the generator and build a new version"; the generator is deterministic and byte-reproducible).

| Layer (`provenance.cohort`) | Rules | Content |
|---|---:|---|
| `agentic-much-baseline` | 293 | Every paper heuristic not already encoded, with v1 semantics: any-depth paths, substring logins, author patterns applied to commit identities, co-author trailers, PR authors and PR/issue participants |
| `2026-11-14` | 200 | The re-audited lifecycle catalogue; 29 root-only path rules widened to any depth where the baseline required |
| `extended` | 28 | GitHub App identities (Claude, Copilot coding agent, Devin, Gemini CLI), the Claude Code commit/PR footer, Copilot and Codex-connector PR authors, review bots (Codex, Gemini Code Assist, CodeRabbit, Sourcery) as **review participation**, Aider's `(aider)` name suffix, Lovable's sync app, Amp's `Amp-Thread-ID` trailer (provisional, `corroborating`) |

All 280 paper heuristics are accounted for in `baseline-mapping.csv`: covered 109 · widened 29 · added 60 · covered+added 69 · rejected 13 (bare `Claude`, `ChatGPT`, `Codex`, `cursor`, `Copilot`, `cline`, `junie`, `aider`, `AI [Aa]ssistant`; placeholder `cline@example.com`; the Abacus release bot; duplicate `claudecode/` branch; `CURSOR.md`, which has no Cursor contract). The rejection ledger has 107 entries.

Rule composition (computed from `packs/2026-11-15.json`):

- **By rule channel**: file 150 · author 84 · committer 81 · co_author 76 · branch 29 · pr_author 28 · pr_commenter 24 · issue_commenter 22 · hidden_ref 8 · custom_trailer 7 · workflow 4 · label 4 · pr_reviewer 4.
- **By lifecycle**: current 471 · legacy 23 · retired 8 · recovery-only 8 · optional 6 · compatibility 4 · anomalous 1.
- **By semantics**: authorship 242 · configuration 130 · activity 60 · review_participation 51 · orchestration 15 · historical_lineage 11 · recovery_checkpoint 8 · generated_code 3 · ambiguous_lineage 1.
- **Confidence**: strong 510 · corroborating 6 · composite-only 5; collision risk low 333 · **medium 187** · high 1.
- 516 of 521 enabled; `default_state` default-on 506 · recovery-only 8 · opt-in 6 · configurable 1; forge `any` 520 · `gitlab` 1.

**Decisions encoded** ("detect broadly, count narrowly"): adjacent families (SpecKit, Serena, Rulesync, Taskmaster) and the watch family ChatGPT have rules and store evidence but stay out of the coding-agent denominator; Copilot Autofix (`Co-authored-by: Copilot Autofix powered by AI`) is a Copilot *variant* with every eligibility flag false; review bots count as `review_participation`, never authorship; product-owned configuration matches at any depth unless a rule documents root-only loading.

**Replay check against run #101** (`scripts/check_trace_pack.py --run 101`, no API calls, re-evaluating stored file/branch evidence of 14,480 repos): repo–agent pairs recovered via file/branch 11,341 / 20,139 under `2026-11-14` vs **16,774 / 20,139** under `2026-11-15`; not recovered 5,457 → **25** — nearly all deliberate rejections (`CURSOR.md` in translated docs, `opencode.jsonl` fixtures, Dependabot branches containing `opencode/`, `revert-…-codex/` branches, `CLAUDE.md.example`).

**What run #166 actually exercised**: 249 distinct rule ids and 62 distinct families appear in its 756,215 rows across 14,416 repos with any evidence. Rows by `(lifecycle, semantics)`: current/authorship 336,666 · current/activity 170,724 · current/review_participation 134,838 · unsafe-rejected/rejected_noise 81,244 · current/configuration 28,565 · current/generated_code 3,681 · legacy/historical_lineage 148 · compatibility/configuration 143 · retired/historical_lineage 71 · legacy/activity 70 · retired/activity 47 · current/orchestration 10 · legacy/configuration 5 · current/ambiguous_lineage 3.

## 6.10 The `2026-11-15` builder bugs and what they did to run #166

Found 2026-11-29 (`docs/findings/2026-11-29-product-attribution-within-families.md`), all caused by the generator copying from the wrong place:

| Bug | Mechanism | Effect on run #166 |
|---|---|---|
| **Adjacent/watch rules filed under Aider** | `template()` picks an existing `2026-11-14` rule *of the same family* to copy `lineage` from; SpecKit, Serena, Taskmaster, Rulesync and ChatGPT had none, so it fell back to `previous["rules"][0]` — an Aider rule — and `make_rule()` deep-copied its `rollup_family: "aider"` (and `semantics.layer: executor` instead of `framework`). The matcher stores `canonical_family_id = rollup_family`. | **429 repos with `family_id = 'aider'`, only 48 with real Aider evidence (381 = 89% misfiled)**. `agent`/`family_name` columns were right, so headline adoption (grouped by agent name) shows Aider 48; but the family filter, evidence exports and the lifecycle grouping were wrong — a repo with Serena *and* SpecKit became one merged card and lost a name (per-repo lists: Serena 277 vs 286 evidence repos, SpecKit 87 vs 93). The summary's `Aider: 611` is a hit count. |
| **One file, two statuses** | The builder tests each baseline pattern against existing rules with sample paths; `.cursorrules` has no extension, so samples included folder forms `.cursorrules/x.md`; the legacy rule matched 1/4 samples → neither covered nor widened → a new rule was added with lifecycle taken from the *family category* (`current` for active Cursor). | `cursor.legacy-rules` (legacy, root-only) and `cursor.baseline.file.cursorrules` (current, any depth) both fire: 155 repos match the baseline rule, 139 both; one Cursor card is ticked "currently configured" *and* "legacy marker". 80 Cursor cards are configured only because of it; 73 repos' only Cursor evidence is `.cursorrules`; 79 of the 155 matches are `.gitignore` lines. OpenHands has the same clash, unexercised. |
| **Compatibility twins** | Same cause: six baseline rules (`devin.baseline.file.windsurf`/`windsurfrules`, `zoo-code.baseline.file.roo`/`roorules`, `kilo-code.baseline.file.kilocode`/`kilocodeignore`) labelled `current` beside `compatibility` rules for the same paths. | No card changes (both count as current), but the lifecycle filter shows one file under two statuses: 61 repos `.windsurfrules`, 34 `.windsurf/`, 13 `.roo/`, 6 `.kilocode/`, 4 `.roorules`. |
| **Retired families written as legacy** | 13 baseline rules (Brokk 1, GPT-Engineer 6, Sweep 6) say `legacy` beside `retired` siblings. | Both are history only; 5 Brokk rows affected. |

**Fix: pack `2026-12-01`** (frozen 2026-12-01 04:43): 40 corrected rules, nothing added, removed or renamed (17 rollups; 8 layers; 3 → `deprecated`; the OpenHands split `(?:^|/)\.openhands/(?:skills|microagents)/.+$` vs `(?:^|/)\.openhands/(?!(?:skills|microagents)/)`; 6 compatibility twins; 13 retired). A new **release gate** in `scripts/check_trace_pack.py` (`consistency_checks`): every rule rolls up to its family's rollup; within a family, path rules that can match the same path share one lifecycle (paths generated by expanding each regex); every rule of a `retired` family is `retired`. On `2026-11-15` the gate reports 39 problems (17 + 13 + 9 path pairs); on `2026-12-01`, none.

**Run #166 is not re-scanned; it is to be *rebuilt*.** A re-scan "can't repeat run 166": it read each repo's newest 100 commits/PRs/issues live with no date pin, and would mix the fix with weeks of repo changes. A rebuild from stored rows is exact because no correction can match a path that no `2026-11-15` rule matched (the only regex change splits `.openhands/`, and #166 has no rows under the skills folders); the trial rebuilt all 14,416 evidence-bearing repos under `2026-11-15` first and reproduced the stored cards, agent lists, panel totals, repos-with-signal and per-agent counts exactly. Expected panel changes under `2026-12-01`: ever observed 29,871 → 29,888; currently configured 14,123 → 14,140; historical activity 243 → 104; legacy marker 223 → 84; repos with `family_id = 'aider'` 429 → 48; repos with signal unchanged at 12,974; rows by lifecycle `deprecated` 294 (new), `compatibility` 143 → 421, `legacy` 223 → 79, `retired` 118 → 123. As of 2026-12-03 the rebuild script (`scripts/rebuild_run.py`) is planned, not written; run #166 still shows `2026-11-15` labels. **Update 2026-12-05:** the cluster's plan (decision ledger 14.9, "label before the confirmatory re-run") replaces the rebuild with one confirmatory re-run of every stack on the pack that labelling produces; the script is still unwritten, and stored runs keep the definitions they were scanned under.

## 6.11 Precision status: what the pack does *not* yet claim

- **Unvalidated.** Every rule carries `provenance.validation`: baseline rules `published-pooled` (the paper's pooled ~99% precision over ~1,200 labelled artefacts — pooled, not per rule); everything else `unvalidated`. 223 of 516 positive rules have no measured precision; 321 rules' lifecycle defaulted to `current` without a source check.
- **Protocol** (`scripts/trace_pack_validation_sample.py`, rewritten for the 2026-12-05 labelling protocol in PR #6, with opaque rater sheets added in PR #7; [15](15-known-defects.md) L-1 to L-8): `draw --run <id> --stack <s> --pulse <beacon> [--groups strata.json]` samples only counted evidence (current presence, coding-agent families, no review, no `Generic`), **60 rows per stratum split 40 single-source / 20 corroborated**, `.gitignore` strata allocated by line type, one row per repo per stratum, at most two per repo per stack and three repos per owner per stratum, plus a 20% reserve; the seed comes from a public beacon pulse; `audit` draws the engineered human audit from the manifest (50 vague, 25 headline, 10 clear-cut, 15 decoys from `Generic`-only repos; `--sizes` for the pilot) and warns when only decoys have a link shape; `rater-sheet` gives each rater a shuffled sheet without the detector's call, with opaque ids (`R001`…) and the id key written separately (`--key-out`), and `agree --key` maps them back ([15](15-known-defects.md) L-8); `agree` reports kappa, Gwet's AC1 and the direction of AI–human disagreement; `score` reports `unsure` excluded and as false, per sub-stratum and population-weighted; `apply` keys precision by (rule, evidence source), refuses a rule scored twice for one source or a stratum mixing sources, never changes a class without decided labels, and writes pooled strata as `pooled`; `agree --manifest` adds per-group agreement, the per-stratum screen and the decoy trigger. Families are filtered by name, review strata are opt-in (`"review": true`), and audit-only strata (`"audit_only": true`) draw 10. `.gitignore` hits held out of the headline (`normalized_only`, D-18) go to their own stratum, `gitignore-held-out` (20 items). That stratum never corroborates, `score` reports it on its own line with gate `held-out`, and `apply` leaves rules alone for it ([15](15-known-defects.md) L-7). The original design (before the rewrite) was: top-10 families × channel get their own strata; others pooled per channel; ignored-only file mentions separate. 60 is "the smallest round size that can clear the bar with one false positive (59/60 gives a lower bound of 0.911); 30/30 reaches only 0.886". Two raters (TP/FP/unsure/404), adjudication, negative controls (humans named Claude/Devin/Cody, `cursor[bot]` review-only repos, docs-only repos, forks, templates). `score` computes Wilson 95% intervals; a cell is `strong` only if the lower bound ≥ 0.90. `apply` writes measured precision into a *new* pack version — "frozen packs never change".
- **First-pass spot audit on run #166 (one reader, not two raters)**: `AGENT.md` → Amp 0/30 supportive (142 of Amp's 216 repos rest on it alone); `memory-bank/` → Cline 0/16, `memory_bank/` 0/10; `.pi/` → Pi mostly supportive; `GEMINI.md`, `.serena/` hold up; `codex/` branch alone (1,721 single-source repos; 2,086 under the narrow headline) 5/25 explicit; single-source `.cursor/` 2/20 real folders, 18/20 `.gitignore` boilerplate. The `.gitignore` question is called "the largest open precision issue".
- **Reporting rule**: report **baseline-comparable** (rules with cohort `agentic-much-baseline` or `2026-11-14` rules with non-empty `provenance.baseline_patterns`) and **extended** (all positive rules) separately; report per-channel counts and their union as a lower bound; keep configuration presence separate from activity; keep adjacent families separate. For an exact replication of the papers, run `2026-10-19`.
- **Products inside families** (Claude Code CLI vs Action vs web; Codex review vs local vs cloud) are not modelled: on run #166 only 2.3% of 10,941 Claude Code repos, and 53% / 57% / 59% of Codex / Devin / Copilot repos, are attributable to products; Antigravity, Gemini CLI, Zoo Code show 0 for lack of exclusive rules. The proposed design (per-rule `products` sets, a separate `model` field, a versioned `(pack_version, rule_id) → products` map, ≥50% attributable gate) is not implemented.
