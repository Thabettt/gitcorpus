# Product attribution within families

> **Status check (2026-12-03):** Since this note, the fix plan's pack `2026-12-01` was built and frozen on 2026-12-01 (rebuilding run 166 under it is still pending; see [`../trace-pack-2026-12-01.md`](../trace-pack-2026-12-01.md)). The proposed per-product breakdown inside families is not implemented. This is a dated record; for the current state see the [README](../../README.md).

**Date:** 2026-11-29
**Pack:** `2026-11-15`
**Data:** run 166 (14,416 repos, 756,215 evidence rows, status `partial`; channels file, author, branch, label, bot, commit_trailer, pr_metadata, issue; `hidden_ref` off; last 100 commits/PRs/issues per repo)
**Script:** [`scripts/family_product_split.py`](../../scripts/family_product_split.py)

## Question

A family counts one product lineage once. For example, Gemini CLI, Gemini Code Assist and
Antigravity are one family, and Windsurf and Devin are one family. The proposal is to also
record **which product inside the family** produced each fingerprint, so products in a
family can be compared.

Two things to settle:

1. Can this be done today, and what would it need?
2. How much of the real evidence can actually be attributed to a single product?

## What exists today

- Every evidence row stores `family_id`, `rule_id`, `observed_as` and `variant`
  ([`src/store/models.py`](../../src/store/models.py)). The per-repo family summary also
  collects the set of `observed_as` values and variants
  ([`src/detect/orchestrator.py`](../../src/detect/orchestrator.py)).
- The pack rarely fills these fields with a product. In the 14 families that list aliases,
  predecessors or variants, most rules repeat the family name in `observed_as`. Two
  families have no product-level label at all (Kiro, Kimi Code CLI).
- Two fields are used for the same thing. Windsurf, a predecessor, is stored in `variant`.
  Lingma, Sketch and Roo Code, also predecessors, are stored in `observed_as`.
- No report groups by product. Everything groups by family.

So the storage is in place, the labels are missing, and the reporting doesn't exist yet.
Because every row keeps `pack_version` and `rule_id`, a product map keyed on those two can
label runs that are already stored. No re-scan is needed (see
[Where the mapping lives](#where-the-mapping-lives)).

## Method

I assigned each positive rule in 13 families one label:

- **a product:** only that product emits it, e.g. `copilot-swe-agent` → Copilot coding agent
- **`shared`:** more than one product in the family emits or reads it, e.g. `CLAUDE.md`,
  `.cursor/`, `GEMINI.md`
- **`model`:** it names the model, not the tool, e.g. `Co-authored-by: Claude Opus 4.6`,
  `Gemini 2.5 Pro`

The full mapping is the `MAP` table in the script. Each label was then checked against the
evidence and against vendor documentation (see [Verification](#verification)), and changed
where either contradicted it. It has **not** been validated by hand-labelling.

Then, for every repo with evidence in a family, I asked: does the repo's evidence point to
exactly one product, to several, or only to `shared`/`model` rules?

## Results (run 166, verified mapping)

| Family | Repos | One product | Several products | Only shared / model | Products seen (repos) |
|---|---:|---:|---:|---:|---|
| Claude Code | 10,941 | 257 (2.3%) | 0 | **10,684 (97.7%)** | GitHub Action 257 |
| Codex | 3,994 | 1,899 | 200 | 1,895 (47.4%) | code review 1,218 · CLI/app (local) 999 · cloud 87 |
| Copilot | 1,635 | 896 | 74 | 665 (40.7%) | coding agent 839 · Autofix 205 |
| Cursor | 1,579 | 651 | 0 | 928 (58.8%) | cloud agent 651 |
| Gemini / Antigravity | 782 | 206 | 0 | **576 (73.7%)** | Code Assist 206 · Gemini CLI **0** · Antigravity **0** |
| Devin | 375 | 213 | 0 | 162 (43.2%) | Devin 212 · Windsurf **1** |
| Zoo Code | 61 | 0 | 0 | **61 (100%)** | Roo Code 0 · Zoo Code **0** |
| Kimi Code CLI | 19 | 5 | 0 | 14 | Kimi Code CLI 5 |
| DeepSeek Harness | 4 | 4 | 0 | 0 | base 4 |
| Qoder | 2 | 2 | 0 | 0 | Qoder 1 · Lingma 1 |
| Abacus, Freebuff, Shelley | 0 | | | | no evidence in this run |

## What this shows

**1. How much can be attributed depends heavily on the family.**

- **Codex (53%) splits best, but less than it first looked.** Code review
  (`chatgpt-codex-connector`) and local use (`.codex/`) are clearly separable. The biggest
  Codex signal, `codex/` branches (2,720 repos), is not documented by OpenAI as a cloud
  marker, and the Codex app also creates branches, so it can't be credited to one product.
  An earlier draft counted it as Codex cloud and reported 99%.
- **Rebrands don't split.** Devin still reads `.windsurf/` and `.windsurfrules`, and Zoo
  Code still reads `.roo/` and `.roorules` (lifecycle `compatibility`). Those files are
  shared between the old and new product, not proof of the old one. Only the predecessor's
  own identities (`windsurf-bot`, `cascade@windsurf.ai`, the `Roo Code` author name) are
  exclusive, and they matched 1 and 0 repos. So "Windsurf vs Devin" and "Roo vs Zoo" can't
  be measured from this evidence. An earlier draft of this note counted the compatibility
  files as Windsurf and reported 176 Windsurf repos. That was wrong.
- **Copilot (59%) and Cursor (41%) split in only one direction.** Their cloud agents sign
  their work (`copilot-swe-agent` and `copilot/` branches; `cursoragent@cursor.com`). The
  IDE products leave only config files, which every product in the family reads. So
  "coding agent vs IDE" can't be measured. Only "coding agent vs can't tell" can.
- **Claude Code (2%) and Gemini (26%) mostly don't split.** Their most common fingerprints
  are shared: `CLAUDE.md`, `.claude/`, the `noreply@anthropic.com` co-author and the
  "Generated with Claude Code" footer are written by the CLI, the desktop app, the web app
  and the GitHub Action alike. `GEMINI.md` and `.gemini/` are read by Gemini CLI and by
  Gemini Code Assist.

**2. The families with the most evidence split the worst.** Claude Code makes up 10,941 of
the repos measured here, and 98% of it can't be pinned to a product. Any product comparison
must report the "can't tell" share, or it will be misleading.

**3. Some products in a family have no fingerprint at all.**

- **Antigravity:** no rule matches anything Antigravity-specific. The family is named after
  it, but it shows 0.
- **Gemini CLI:** has identity rules (`gemini-cli`, `gemini-cli[bot]`) but 0 repos. In
  practice its use shows only through the shared `GEMINI.md` and `.gemini/`.
- **Zoo Code:** all 61 repos match `.roo/` or `.roorules`, which both Roo Code and Zoo
  Code read. No rule matches Zoo Code itself.
- **Kiro / Amazon Q CLI:** every rule is Kiro's. The predecessor has no fingerprint.
- **Copilot code review:** no rule for the `copilot-pull-request-reviewer` bot. Codex and
  Gemini Code Assist reviews are detected.

A product comparison would show these at zero because of missing rules, not missing use.

**4. One existing label is wrong, and the rule could be split.**
`antigravity.gemini-project` (`.gemini/`) is labelled `observed_as: "Gemini CLI"`, but
Google documents `.gemini/config.yaml` and `.gemini/styleguide.md` as Gemini Code Assist's
GitHub review config. Gemini CLI documents `.gemini/settings.json` and `.gemini/commands/`.
The one folder rule should become path-specific rules. On run 166 that would credit about
37 repos (`settings.json`) and 14 (`commands/`) to Gemini CLI, and 14 (`config.yaml`) to
Code Assist. Today Gemini CLI shows zero repos.

**5. Model is a third axis.** The Claude Code family matches commit names like
`Claude (glm-4.7)`, `Claude (kimi-k2.5)` and `Claude (MiniMax-M2.1)`. That's the Claude
Code tool running a non-Anthropic model. Tool, product and model are different questions,
and one label can't answer all three.

**6. Shared rules could sometimes be split further.** `claude/` branches (18,723 rows,
1,504 repos) come in recognisable shapes:

- `claude/issue-<n>-…` and `claude/pr-<n>-…` (about 105 repos): the GitHub Action's naming
- `claude/<adjective>-<scientist>-<hex>`: desktop worktree branches
- `claude/<slug>-<5–6 chars>`: likely Claude Code on the web

Splitting the one `claude/` rule into shape-specific rules would move part of the 97% into
named products. This is a lead only: the shapes come from my rough bucketing and need
validation.

## Verification

Each label was checked two ways:

- **Data:** on run 166, who actually produced the fingerprint. This means the PR author on
  PRs whose branch matched, the co-author *names* behind an identity email, and
  co-occurrence with other product signals in the same repo.
- **Docs:** vendor documentation, or vendor staff statements where no docs exist.

| Fingerprint | First label | Data check (run 166) | Docs | Verdict |
|---|---|---|---|---|
| `copilot/` branch | coding agent | 2,982 of 3,044 PRs (98%) opened by `copilot-swe-agent` | — | **confirmed** |
| `Co-authored-by: Copilot <…Copilot@users…>` | coding agent | same email under 4 names: "Copilot" 404 repos, "copilot-swe-agent[bot]" 166, "Copilot Autofix" 124, "Copilot App" 46. 300 of 404 "Copilot" repos have no `copilot/` branch | VS Code briefly added a Copilot co-author to human commits (reverted in 1.119) | **wrong → shared** |
| `Copilot Autofix powered by AI` co-author | Autofix | name is unique to Autofix | — | **confirmed** |
| `codex/` branch | Codex cloud | no bot PR author (the user opens Codex PRs), so it can't be checked | not in OpenAI docs; community reports only; Codex app worktrees start detached and branch on request | **unverified → shared** |
| `chatgpt-codex-connector` reviewer | Codex code review | 1,081 repos as PR reviewer | OpenAI: Codex posts GitHub code reviews (`@codex review` or automatic) | **confirmed** |
| `.codex/` | Codex CLI | paths: `config.toml`, `skills`, `agents`, `hooks.json`, `environments` | local CLI/app config | **confirmed, relabelled CLI/app (local)** |
| `codex` label | shared | 268 repos use exactly `codex`; others are custom (`codex-security-review-current`, `discovered-by-codex`) | official integration is mention-triggered, not label-triggered | **shared, low trust** |
| `cursoragent@cursor.com` | cloud agent | names "Cursor" and "Cursor Agent" | Cursor staff: cloud-agent commits use this identity; local IDE/CLI adds a "Made with Cursor" trailer instead | **confirmed (staff statement, not docs)** |
| `cursor/` branch | cloud agent | only 218 of 386 repos also have a `cursoragent` commit; some names lack the cloud agent's 4-hex suffix | default cloud-agent prefix, but the IDE also uses a worktree branch prefix | **wrong → shared** |
| `claude[bot]` / `claude` PR author | GitHub Action | 42 of 152 repos have no Claude workflow | Claude GitHub App is also used by Claude Code on the web (Auto-fix) | **wrong → shared** |
| `.github/workflows/claude*` | GitHub Action | 256 repos | Action workflow | **confirmed** |
| `claude/` branch | shared | shapes: `claude/issue-N-<ts>` (Action), `claude/<adjective>-<name>-<hex>` (desktop), `claude/<slug>-<id>` (web) | Action `branch_prefix` defaults to `claude/`; desktop `ccBranchPrefix` defaults to `claude` | **confirmed shared; splittable by shape** |
| `gemini-code-assist[bot]` | Code Assist | only that login | Google: Code Assist reviews on GitHub | **confirmed** |
| `.gemini/` | Gemini CLI (pack label) | `settings.json` 37, `commands/` 14, `config.yaml` 14 repos | `config.yaml`, `styleguide.md` = Code Assist; `settings.json`, `commands/` = CLI | **pack label wrong → shared; splittable by path** |
| `.windsurfrules`, `.windsurf/` | Windsurf (first draft) | — | Devin docs: `.windsurfrules` still read; `.windsurf/rules/` is a fallback | **wrong → shared** |
| `devin/` branch | Devin | 359 of 901 PRs opened by Devin bots; no other bot | — | **confirmed** |
| `.kimi/` | shared | 12 of 14 are a bare `.kimi/` ignore entry | not checked | **unverified, kept shared** |

Not checked: the small families (Abacus, Freebuff, Shelley, Qoder, DeepSeek), which have
almost no evidence in run 166.

Sources:
[Codex GitHub integration](https://developers.openai.com/codex/integrations/github),
[Codex app worktrees](https://developers.openai.com/codex/app/worktrees),
[Gemini Code Assist GitHub config](https://developers.google.com/gemini-code-assist/docs/customize-gemini-behavior-github),
[Gemini CLI configuration](https://geminicli.com/docs/get-started/configuration),
[Gemini CLI custom commands](https://geminicli.com/docs/cli/custom-commands/),
[Cursor forum: cloud-agent branch prefix and commit identity](https://forum.cursor.com/t/cloud-agent-custom-branch-prefix-feat-fix-instead-of-cursor-and-commit-author-attribution/163698),
[Cursor forum: co-author in cloud agents](https://forum.cursor.com/t/allow-disabling-cursor-as-co-author-in-cloud-agents/153228),
[Claude Code on the web](https://code.claude.com/docs/en/claude-code-on-the-web),
[Claude Code GitHub Actions](https://code.claude.com/docs/en/github-actions),
[Devin Desktop FAQ](https://docs.devin.ai/desktop/devin-desktop-faq),
[VS Code Copilot co-author reversal (The Register)](https://theregister.com/software/2026/05/04/microsoft-fixes-vs-code-after-copilot-credited-human-code/5223936).

## Further checks

### Model-name rules don't leak across families

A co-author line such as `Claude Opus 4.6` names a model, and many tools run Claude models.
If these rules matched other tools' commits, the *family* would be wrong, not just the
product. On run 166 they don't:

- Every `Claude Opus/Sonnet/Haiku`, `Claude (glm-…)`, `Claude (kimi-…)` and
  `Claude (MiniMax-…)` co-author match carries an `@anthropic.com` email. The largest,
  `Claude Opus 4.6`, matches 1,219 repos. Two author-name matches have no email.
- They add almost nothing. Only 1 of the 10,941 Claude Code repos is found by a model-name
  rule alone.
- `Gemini 2.5 Pro/Flash` and `Codex (gpt-5.2-codex)` match nothing.
- The model names are outdated. Current commits say `Claude Opus 5.5`, `Claude Fable 5`
  and so on, and are caught only by the email rule. Model-level reporting would need
  rules that read the model from any name rather than listing versions.

### Bug: adjacent and watch rules are counted as Aider

All 17 rules the pack added for SpecKit, Serena, Taskmaster, Rulesync and ChatGPT carry
`lineage.rollup_family: "aider"`. The matcher stores `rollup_family` as the evidence's
`family_id` ([`attribution.py`](../../src/detect/attribution.py), `canonical_family_id`),
so their evidence rows say `family_id = 'aider'`. The `agent` and `family_name` columns
are correct (`Serena`, `SpecKit`).

| Run | Repos with `family_id = 'aider'` evidence | With real Aider evidence | Only adjacent-family evidence |
|---|---:|---:|---:|
| 163 | 119 | 15 | 104 |
| 165 | 106 | 13 | 93 |
| **166** | **429** | **48** | **381 (89%)** |

**What it affects:**

- **Evidence rows and anything that reads `family_id`.** This covers the evidence page's
  family filter, evidence exports and analyses such as this note's script.
- **Per-repo agent lists, a little.** A repo's agent list groups hits by `family_id` and
  names each group after its first hit
  ([`orchestrator.py`](../../src/detect/orchestrator.py), `_lifecycle_projection`). A repo
  with two of these families (say Serena and SpecKit) becomes one group and loses one
  name. On run 166 the per-repo lists show Serena 277 (evidence: 286 repos), SpecKit 87
  (93), Taskmaster 16 (17), Rulesync 1 (2) and Aider 48 (48). Their lifecycle flags are
  also merged.
- **Not the headline counts.** Adoption tables and the integrated datasets group by agent
  *name*, so Aider is reported as 48 repos, not 429. The summary's `Aider: 611` counts
  evidence rows, not repos.

**Cause:** `template()` in
[`scripts/build_trace_pack_2026_11_15.py`](../../scripts/build_trace_pack_2026_11_15.py)
picks an existing `2026-11-14` rule of the same family to copy `lineage` from. These five
families had no `2026-11-14` rules, so it falls back to `previous["rules"][0]`, which is an
Aider rule. `make_rule()` then deep-copies its lineage, including `rollup_family`. The
`agent` and `family_name` columns are correct (`Serena`, `SpecKit`), but `family_id` is not.
The same step also copies `semantics.layer` from the template, so the 8 new Taskmaster,
SpecKit, Serena and Rulesync rules say `executor` although their families are `framework`.
No code reads `layer` yet, so no count changes.

**Status:** `2026-11-15` is frozen (`frozen_at` 2026-11-15 02:04), so it can't be patched.
The fix is a new pack and a rebuilt run 166 (see the fix plan below). Any Aider figure
already taken from these runs needs revising. The page
[`trace-pack-2026-11-15.md`](../trace-pack-2026-11-15.md) still says "Not frozen".

**Not a bug (correction):** baseline rules for legacy-only families (Sweep, GPT-Engineer,
Brokk) declare `counts_as_current_presence: true` in the pack. But the matcher forces
current presence and the current ratio to false for any `legacy` or `retired` rule
([`attribution.py`](../../src/detect/attribution.py), `hit_from_rule`), and the stored
rows confirm it. They don't count as current use. The one real overlap is `.cursorrules`,
covered in the next section.

**Also seen:** the integrated datasets put adjacent families into `agents_found` and
`agent_count` (e.g. `…|OpenCode|Serena`, count 6). "Count narrowly" isn't applied there.

### Bug: one file counted as both current and legacy (Cursor, OpenHands)

Cursor moved its rules from a root `.cursorrules` to `.cursor/rules/*.mdc`, so `2026-11-14`
recorded `cursor.legacy-rules` (`^\.cursorrules$`) as legacy: the product kept its name and
changed its format. Whether `legacy` is the best status is discussed below. The bug is a
second rule that `2026-11-15` added for the same file with a different status.

**What happens.** `.cursorrules` is matched by both:

| Rule | Cohort | Lifecycle | Meaning | Match |
|---|---|---|---|---|
| `cursor.legacy-rules` | 2026-11-14 | legacy | historical lineage | `^\.cursorrules$` (root only) |
| `cursor.baseline.file.cursorrules` | agentic-much-baseline | **current** | configuration | `(?:^\|/)\.cursorrules` (any depth, substring) |

So one Cursor card is ticked both "Currently configured" and "Legacy marker, current use
unknown". On run 166:

- 155 repos match the baseline rule, and 139 of them also match the legacy rule. The other
  16 are nested copies (`apps/webapp/.cursorrules`, vendored fixtures), which only the
  any-depth baseline rule reaches.
- 80 Cursor cards are "currently configured" only because of this rule.
- In 73 repos, `.cursorrules` is the only Cursor evidence, so those repos count as current
  Cursor users on the strength of that one file. Under the decision below that is
  intended, since Cursor still reads it. The bug is that the same card is also marked
  legacy.

**Cause.** In [`build_trace_pack_2026_11_15.py`](../../scripts/build_trace_pack_2026_11_15.py),
each baseline file pattern is first tested against the family's existing rules using sample
paths. Because `.cursorrules` has no extension, `file_samples` also tries the folder forms
`.cursorrules/x.md` and `pkg/.cursorrules/x.md`. The legacy rule matches 1 of the 4 samples
and its widened form matches 2, so it is neither "covered" nor "widened". The builder then
adds a new rule, and `make_rule` takes the lifecycle from the **family's category**
(`legacy` only for `legacy-only` families, otherwise `current`), not from the existing rule
for the same file. Cursor is an active family, so the new rule is current. Brokk avoided
this only because its whole family is legacy-only, and Continue because its retired rule
could be widened.

**OpenHands has the same clash, not yet visible.** `openhands.baseline.file.openhands`
(`(?:^|/)\.openhands/`, current) also matches every path of `openhands.legacy-skills`
(`^\.openhands/(?:skills|microagents)/.+$`, legacy). No run has matched the legacy rule yet,
so no counts are affected so far. Every other legacy or retired file rule in the pack was
tested against all current rules, using real paths from every run and generated sample
paths. None overlap, and no branch or identity rule overlaps either.

Of the 155 baseline matches, 79 come from a `.gitignore` line rather than a committed file
(the separate `.gitignore` question below).

**Same cause, no effect on the panel: six compatibility twins.** The builder also labelled
six baseline rules `current` where an existing rule for the same paths says
`compatibility`: `devin.baseline.file.windsurf` and `…windsurfrules` (vs
`devin.windsurf-compat`), `zoo-code.baseline.file.roo` and `…roorules` (vs `zoo.roo-compat`),
`kilo-code.baseline.file.kilocode` and `…kilocodeignore` (vs `kilo.compatibility`). Both
statuses count as current, so no card changes. But the Lifecycle filter shows the same
file under two statuses. On run 166, 61 repos match `.windsurfrules` under both, 34
`.windsurf/`, 13 `.roo/`, 6 `.kilocode/` and 4 `.roorules`.

**Same cause, history only: 13 rules in retired families.** For `legacy-only` families, the
builder wrote `legacy`. But all six such families have status `retired`, and so do their
`2026-11-14` rules. So 13 baseline rules (Brokk 1, GPT-Engineer 6, Sweep 6) say `legacy`
next to `retired` siblings. Both statuses count as history only. On run 166 only Brokk's 5
rows are affected.

**Decision (2026-12-01): `deprecated`.** Both vendors still read these files:

- Cursor's [rules page](https://docs.cursor.com/context/rules) lists `.cursorrules` as
  "Still supported, but deprecated", with Project Rules preferred.
- OpenHands' [skills overview](https://docs.openhands.dev/overview/skills) says
  `.openhands/skills/` and `.openhands/microagents/` remain supported, and recommends
  `.agents/skills/` for new skills.

The pack's guide ([§13.2–13.3](../trace-pack-2026-11-14-guide.md)) gives the two statuses
different meanings:

- `deprecated` means "the product still recognizes the fingerprint, but a newer form is
  preferred".
- `legacy` is a fingerprint of "an earlier product generation or predecessor" that does
  not establish current use.

Each of these files is the same product's older form, and it is still read, so
`deprecated` fits. `2026-11-14` most likely took "legacy" from the vendors' own labels.
`deprecated` was already an allowed status, which the matcher counts as current, but no
rule had used it. The decision also keeps the baseline paper's reading, in which the file
counts as Cursor presence. The status is dated: if a vendor stops reading the file, a later
pack moves it to `legacy`.

### Fix plan: pack 2026-12-01

Both bugs are in `2026-11-15`, which is frozen, so the fix is a new pack version. Packs are
named for the day they are built, zero-padded (the loader checks `YYYY-MM-DD`). If the
build happens on another day, the name follows that day. Nothing below has been started in
the repository. To test the plan, step 1 was prototyped outside
the repository and measured against run 166 without writing to the database. The numbers
below come from that trial.

1. **New pack `2026-12-01`**, built by `scripts/build_trace_pack_2026_12_01.py` from the
   `2026-11-15` catalogue. Rule IDs stay unchanged, including `cursor.legacy-rules` and
   `openhands.legacy-skills`, so rows line up across runs. The notes say the names are
   historical. 40 rules change:

   | Correction | Rules | Change |
   |---|---:|---|
   | Rollup | 17 | `lineage.rollup_family` set to the rule's own family |
   | Layer | 8 of those 17 | `layer: framework` for Taskmaster, SpecKit, Serena, Rulesync |
   | Deprecated | 3 | `cursor.legacy-rules`, `cursor.baseline.file.cursorrules`, `openhands.legacy-skills` |
   | OpenHands paths | 2 | the two `.openhands/` rules split the folder (below) |
   | Compatibility twins | 6 | lifecycle `compatibility` |
   | Retired families | 13 | Brokk, GPT-Engineer and Sweep baseline rules: `legacy` → `retired` |
   | Historical flags | the same 13 | current presence and current ratio off in the pack itself |

   **Details:**
   - **The three deprecated rules** get:
     - meaning `configuration`, current presence on, historical attribution off;
     - a note naming the preferred form;
     - the vendor's docs as the source, checked 2026-12-01.

     The old note "Legacy marker present; current use unknown" must go, because the
     panel's legacy-marker box looks for that exact text.
   - **OpenHands:** `openhands.legacy-skills` becomes
     `(?:^|/)\.openhands/(?:skills|microagents)/.+$` (any depth).
     `openhands.baseline.file.openhands` becomes
     `(?:^|/)\.openhands/(?!(?:skills|microagents)/)`. Each path then has one status, and
     together the two rules still cover every `.openhands/` path, so the baseline floor
     holds.
   - **Brokk:** `brokk.baseline.file.brokk` also gets meaning `historical_lineage`, like the
     other historical file rules. After this, no historical rule has `configuration`
     meaning.
   - **`baseline-mapping.csv`** is copied over, with the `.openhands/` row naming both
     rules.
   - **The `2026-11-15` generator** stays as the frozen pack's record, with a comment
     pointing at the bugs.

   The prototype loads through `pack_from_document` and passes `validate_pack`.
2. **Release-gate checks** in `scripts/check_trace_pack.py`, applied from `2026-12-01`,
   with tests in `tests/unit/test_trace_pack_2026_12_01.py`:
   - **Rollup:** every rule's `rollup_family` equals its family's. Every family rolls up to
     itself, so no alias list is needed.
   - **One status per path:** within a family, rules that can match the same path have the
     same lifecycle. Paths come from expanding each regex (each alternative, `.+` as
     `x.md`, root and nested). Exceptions need a listed reason.
   - **Retired families:** every rule in a `retired` family is `retired`.

   On `2026-11-15` these checks flag the 17 rollups, 9 path pairs (Cursor, OpenHands, the
   six twins and a Brokk pair) and the 13 retired-family rules. On the prototype they flag
   nothing. All three bugs come from the 11-15 builder copying from the wrong place. The
   gate catches that class of bug whatever builder made the pack.
3. **Rebuild run 166 under `2026-12-01` from its stored rows, rather than re-scanning.**
   - **Why not re-scan:** a re-scan can't repeat run 166. That run read each repo's newest
     100 commits, PRs and issues live, with no date pin. It took 5 h 40 min and ended
     `partial` (1 incomplete shard). A re-scan today would mix the fix with weeks of repo
     changes.
   - **Why a rebuild is exact, and checked:** no correction can match a path that no
     `2026-11-15` rule matched. The only regex change splits `.openhands/` between two
     rules, and run 166 has no rows under the skills folders. The trial confirmed the
     method:
     - Rebuilding all 14,416 repos from their stored rows under `2026-11-15` reproduces
       the stored cards and agent lists. It also reproduces, exactly, the summary's panel
       totals, its count of repos with signal, and its per-agent counts.
     - Recomputing the changed rules' rows with the old pack reproduces every stored
       label.
   - **How:** a script, `scripts/rebuild_run.py`, writes a new run with `pack_version
     2026-12-01` and `rebuilt_from: 166`:
     1. Copy run 166's rows with the new labels.
     2. Rebuild each repo's document (cards and agent list), the agent facets
        (`detection_repo_filters`) and the summary.
     3. Write the export bundle (`bundle.json`, `corpus.csv`, `detections.csv`) with the
        existing writers.
     4. Copy the summary fields that don't depend on labels from run 166: commit ratio,
        partial channels, unavailable repos and token pool. The per-repo contributions
        weren't kept, because `detection_checkpoints` is emptied after a run.
   - **Guards:**
     - The script first rebuilds the source run under its own pack, and stops on any
       difference.
     - It refuses a pack that adds rules, or widens a match beyond what an old rule
       already matched.
   - **Afterwards:** re-run the analysis snapshot on the new run.

   Run 166 stays as it is. Expected result:

   | Run 166 panel | Now | Rebuilt |
   |---|---:|---:|
   | Ever observed (cards) | 29,871 | 29,888 |
   | Currently configured | 14,123 | 14,140 |
   | Historical activity | 243 | 104 |
   | Legacy marker | 223 | 84 |
   | Current activity, review, orchestration, recovery, ambiguous, authored commits | | unchanged |
   | Repos with signal | 12,974 | 12,974 |
   | Repos with `family_id = 'aider'` | 429 | 48 |

   **Behind these numbers:**
   - **Aider:** the 381 misfiled Aider cards become 398 cards of their own families: Serena
     286, SpecKit 93, Taskmaster 17 and Rulesync 2. That gives the +17 in the first two
     rows.
   - **Agent lists:** per-repo lists gain Serena (9 repos), SpecKit (6), Taskmaster (1) and
     Rulesync (1), where a merged card had hidden them.
   - **Cursor:** keeps its 80 configured cards and leaves the historical and legacy-marker
     boxes (−139). The summary's Cursor row count goes from 13,891 to 14,030, because the
     root `.cursorrules` rows now count as current.
   - **Rows by lifecycle:** `deprecated` 294 (new); `compatibility` 143 → 421; `legacy`
     223 → 79; `retired` 118 → 123; `current` 674,487 → 674,054.

   **Other runs on `2026-11-15` aren't rebuilt.** Runs 163–165 are cancelled or failed
   attempts at the corpus that run 166 completed. Runs 161, 170 and 172 are 10–16-repo test
   runs. They get a note that `2026-12-01` supersedes them.
4. **Matcher hardening, optional.** In `_lifecycle_projection`
   ([`orchestrator.py`](../../src/detect/orchestrator.py)), "currently configured" checks the
   card's running `current_presence`, not the hit's own. So the result can depend on hit
   order. Nothing can trigger this after step 1, and the trial found no affected repo
   before or after. Using the hit's own flags removes the order dependence. This is a
   separate small commit, with a test, and it changes no numbers.
5. **Freeze `2026-12-01`** once the gate passes. This needs the maintainer's go-ahead.
   *Done: frozen 2026-12-01 04:43, and the stored pack matches `packs/2026-12-01.json`.*
6. **Docs:**
   - `docs/trace-packs.md`: a new row, the corrections, and the first use of `deprecated`.
   - A new `docs/trace-pack-2026-12-01.md` page, with the decision and its sources.
   - `docs/trace-pack-2026-11-15.md`: fix "Not frozen", and mark the pack superseded.
   - Guide §20.2: remove "deprecated but supported compatibility paths" from the list of
     historical evidence, since it contradicts §13.2.

Out of scope unless asked:

- counting adjacent families in the datasets' `agent_count`
- product labels
- treating `.gitignore` mentions differently from committed files. 79 of the 155
  `.cursorrules` matches are `.gitignore` lines.
- duplicate rows where two current rules match one file (e.g. 454 repos with two Copilot
  instructions rows). They inflate row counts, not cards.
- a source check of the other 52 baseline-added rules that remain `current` with "dates
  not established". None overlaps a rule with another status. The one early OpenHands
  file among them, `.openhands_instructions`, has no hits in run 166.

### Precision this plan doesn't cover

The plan makes the pack consistent: one status per path, the right family for each rule,
and lifecycle that matches family status. It doesn't show that each fingerprint is right.

- **Validation:** 223 of the 516 positive rules (the `2026-11-14` and `extended` cohorts)
  have no measured precision. The 293 baseline rules carry the paper's precision of 0.99,
  but that figure is pooled over all its heuristics, not measured per rule.
- **Lifecycle basis:** 321 rules' status was never checked against a source; they
  defaulted to `current`. `.cursorrules` shows that even a source-checked status can need
  a second look.

Spot checks on run 166 found real problems in weak, single-source rules:

| Rule | Run 166 | Problem |
|---|---|---|
| `amp.baseline.file.agent-md` (`AGENT.md`) | 142 of Amp's 216 repos rest on it alone | `AGENT.md` is a common variant of the shared `AGENTS.md`, so it is weak evidence for Amp |
| `cline.baseline.file.memory-bank-2` (`memory_bank/`) | 10 repos, none with other Cline evidence | 8 are `coordination/memory_bank/`, which looks like an orchestrator's layout; all 10 have Claude Code evidence. 1 is a Rust module named `memory_bank` |
| `pi.baseline.file.pi` (`.pi/`) | 158 of Pi's 217 repos rest on it alone; 111 are a `.gitignore` line | plausible, but unverified |
| fixtures and vendored copies | e.g. `tests/corpus/kimi/…/.kimi/kimi.json`, a vendored `cursor-pack` plugin | test data counts as use |

**First-pass audit (2026-12-01).** This is one assistant reading files, not the two-rater
protocol. For each weak rule, it sampled repos where that rule alone carries the family,
fetched the matched file or `.gitignore` from GitHub, and read it:

| Rule | Sampled | Supports the product | Reading |
|---|---:|---:|---|
| `AGENT.md` → Amp | 30 | 0 | Generic agent guides (several titled "AGENTS.md" or written for "Claude, GPT, Copilot"), subagent definitions, and docs about an "agent" component of the project itself |
| `memory-bank/` → Cline | 16 | 0 | Generic agent memory files; one names "OpenAI Codex" as owner |
| `memory_bank/` → Cline | 10 | 0 | 8 Claude-flow `coordination/memory_bank/` layouts, a Rust test module, a generic notes file |
| `.pi/` → Pi | 20 | most | `.gitignore` lines next to `.claude/` and `.codex/`, often commented "pi agent local state"; `.pi/` config files. Nothing contradicts Pi |
| `GEMINI.md` → Gemini family | 15 | most | Gemini CLI context files, many pointing at `AGENTS.md`. The family includes Gemini CLI, so this holds |
| `.serena/` → Serena | 15 | all | `.gitignore` entries and Serena project files |
| `codex/` branch → Codex (1,721 single-source repos) | 25 | 5 explicit | PR bodies in Codex's usual style (summary bullets, testing notes), opened under the user's account. Only 5 name Codex, and none carries a task link. Consistent with Codex, but the branch alone can't confirm it |
| `.cursor/` → Cursor (357 single-source repos) | 20 | 2 configured | 18 are `.gitignore` lines, mostly in boilerplate lists of tool folders (`.claude/ .codex/ .cursor/ .gemini/`) or "IDE configs". Only 2 are real `.cursor/` folders (`rules/`, `mcp.json`) |

So `AGENT.md` and `memory-bank` are not evidence for Amp or Cline. On run 166 they create
about 142 Amp and 22 Cline cards that have no other support. `.pi/`, `GEMINI.md` and
`.serena/` hold up. `codex/` branches are plausible but unconfirmed. Single-source `.cursor/`
evidence is mostly a `.gitignore` line from a boilerplate list. That makes the `.gitignore`
question, listed above as out of scope, the largest open precision issue: it decides whether
such repos count as "currently configured".

Substring matching is not a problem. Only 3 matches anywhere hit a longer file name (e.g.
`.cursorrules-integration.md`). The `claude*.yml` workflow matches are intended.

**What it would take:** a per-rule validation sample, done the way the paper did it, by
raters on sampled files. It would start with the rules that alone carry a family for the
most repos, in the 2026-11-15 rule names:

1. `codex.branch` (1,721 repos)
2. `claude.project` (861)
3. `claude.project-tree` (791)
4. the Anthropic co-author rule (644)
5. `codex.project` (584)
6. Claude's generated PR body (438)
7. `.cursor/` (357)
8. GEMINI.md (288)
9. `.serena/` (272)

**What a later pack can change:**

- **A rebuild can do most of it.** It can drop or narrow matches, and move stored paths
  between rules.
- **New fingerprints need a fresh scan.**
- **Weak baseline rules can't simply be deleted.** That would break comparability with the
  paper, so they would be marked down instead, for example to `corroborating` confidence
  or default-off outside baseline-comparable runs.

### More families with several products

Families that list no aliases can still contain several products, as Codex, Claude Code
and Cursor do. Looking at the distinct identities on run 166 turns up more candidates.
These are **not verified**:

| Family | Separate traces seen | Possible products |
|---|---|---|
| CodeRabbit | `coderabbitai` reviewer (1,113 repos); `CodeRabbit <noreply@coderabbit.ai>` commits (6); `coderabbit/` branches (8) | PR review app vs commits or branches from its fix or docstring features |
| OpenCode | `opencode-agent` GitHub login (10); `noreply@opencode.ai` commits (6+) | GitHub agent vs CLI |
| Amp | `amp@ampcode.com` commits (54); `ampagent` login (20) | CLI vs a hosted agent |
| Qodo | `.qodo/` (10); `.pr_agent.toml` (4) | Qodo IDE vs Qodo Merge (and the separate ambiguous family) |
| DeepSource | `deepsource-autofix` bot (5); `.deepsource.toml` (13) | Autofix vs analyzer config |

The design below applies to these the same way. Each needs the same data-and-docs check
before it gets a products list.

## Proposed design

### Principles

1. **The family stays the counting unit.** Adoption, the commit ratio and every existing
   metric are still counted per family. Products are a breakdown *under* a family, used
   only for comparisons inside it. Families are never split.
2. **A product is credited only on exclusive evidence.** Shared evidence is never divided
   among products, proportionally or otherwise.
3. **Uncertainty is part of the result.** Every product breakdown reports how many of the
   family's repos it couldn't attribute.

### Data model

**Family: an explicit product list.** Each multi-product family gets a `products` list
naming every product that can produce its evidence, including predecessors:

```json
{"id": "devin", "products": ["Devin", "Windsurf"]}
{"id": "google-antigravity", "products": ["Gemini CLI", "Gemini Code Assist", "Antigravity"]}
```

`aliases` keeps its current meaning (other names for the family) and is no longer used to
mean products.

**Rule: the set of products that could have produced it.** Each rule gets
`products: [...]`, a subset of the family's list:

| Rule | `products` | Meaning |
|---|---|---|
| `copilot.baseline.branch.copilot` | `["Copilot coding agent"]` | exclusive: credits the product |
| `devin.baseline.file.windsurfrules` | `["Windsurf", "Devin"]` | narrows the family, credits nothing |
| `claude.project` (`CLAUDE.md`) | all four Claude Code products | family-level only |

This replaces a single `product` value with `shared` as a catch-all. It keeps partial
information (".windsurfrules means Windsurf or Devin, never anything else") and prevents
the mistake the first draft made, where a compatibility file was credited to the
predecessor. Rules default to the whole family's list, so single-product families need no
changes.

**Rule: a separate `model` field.** It holds the model the fingerprint names, e.g.
`Claude Opus 4.6`, `glm-4.7`, `Gemini 2.5 Pro`. It's independent of `products`, so a rule
can say both "Claude Code, any product" and "model GLM-4.7". Tool, product and model are
three separate questions.

**`variant` and `observed_as`.** `variant` is kept only for sub-builds that live inside one
product (`dsh-superagent`). Copilot Autofix and Windsurf become products. `observed_as`
stays as the human-readable "what matched" label and is no longer used for attribution.

### Where the mapping lives

The rule → products mapping goes in a **separate, versioned product map** keyed by
`(pack_version, rule_id)`, kept with the analysis code. It doesn't go inside the pack.

- **Old runs can be labelled without re-scanning,** because every evidence row already has
  `pack_version` and `rule_id`. Run 166 can be labelled today.
- **It respects the pack rule** that packs are independent and frozen. Nothing from a later
  pack is applied to an earlier pack's evidence. The map for `2026-11-15` describes
  `2026-11-15` rules.
- **It can change after validation** without freezing a new pack each time.

Once a map has been validated, a later pack version can carry it in its rules. From then
on, the pack is the source and the map for that version is generated from it.

### Counting rules

For each family and each repo:

- **Product present:** at least one matched rule lists that product alone. A repo can have
  several products present.
- **Narrowed:** no exclusive rule matched, but every matched rule lists a subset of the
  family's products. Report the subset, e.g. "Windsurf or Devin" or "Gemini CLI or Code
  Assist".
- **Family only:** some matched rule lists the whole family.

The product report shows, per family: the repo count for each product, the narrowed and
family-only counts, and the attributable share.

### When a comparison is allowed

A product comparison is reported only when both conditions hold:

1. **Enough attribution.** Most of the family's repos are attributable. Proposed threshold:
   at least 50%. On run 166 only Codex (53%), Devin (57%) and Copilot (59%) pass.
2. **Comparable fingerprints.** The products being compared are detected through the same
   kind of evidence. Cloud agents sign their work and IDE products don't, so "Copilot
   coding agent: 839 repos vs Copilot IDE: 0" is an artefact of the method, not a finding.
   Codex code review (a reviewer login) vs Codex local use (a config folder) is also not
   like for like. Compare a reviewer with a reviewer, a signing agent with a signing
   agent, a config file with a config file.

If either condition fails, the report shows the counts as descriptive only, with a note,
and makes no comparative claim.

### Pattern work before any publication

1. **Split shared rules where a documented discriminator exists:**
   - `.gemini/` by path: `config.yaml` and `styleguide.md` → Code Assist; `settings.json`
     and `commands/` → Gemini CLI
   - `claude/` branches by name shape: `claude/issue-N-<ts>` and `claude/pr-N-…` → Action
   - `cursor/` branches with the cloud agent's 4-hex suffix → cloud agent, only once
     validated
2. **Add missing products,** so a zero means no use and not a missing rule: Antigravity,
   Zoo Code's own paths, Copilot code review (`copilot-pull-request-reviewer`).
3. **Fix the `.gemini/` label** in the pack (`observed_as: "Gemini CLI"` → family-level).
4. **Settle the unverified rules** (`codex/` branches, `.kimi/`, `codex@openai.com`) from
   vendor docs or a controlled test before they can credit a product.

### Validation

Use the same protocol as the pack. Two raters label a stratified sample per (family,
product) cell, and a product label is used for comparisons only if its precision has a
Wilson lower bound of at least 0.90. Labels resting on forum or staff statements (Cursor,
`codex/`) are sampled first.

### What's needed

| Piece | Change |
|---|---|
| Product map for `2026-11-15` | new data file plus a loader; `family_product_split.py` is the prototype |
| Reporting | a product breakdown under each family, with the three counts and the two gates |
| Pack | none at first; later, a new version with `products` and `model` on each rule |
| Re-scan | none |

## Caveats

- The rule → product mapping was checked against data and docs (see Verification), but
  several verdicts rest on community or staff statements, not official docs. It should
  still be hand-labelled per family.
- The prototype script still uses one label per rule (`shared` instead of a product set),
  so it reports "family only" and "narrowed" together as "only shared / model".
- The 50% threshold in "When a comparison is allowed" is a proposal, not a derived value.
- Run 166 is `partial` and looks only at the last 100 commits, PRs and issues per repo.
  `hidden_ref` was off, which hides DeepSeek's variant ref and Shelley's tour ref.
- "One product" means the repo's evidence in this run points to one product. It doesn't
  mean the repo used no other product in the family.
