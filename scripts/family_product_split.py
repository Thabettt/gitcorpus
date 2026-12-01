"""Measure how far evidence in a 2026-11-15 run can be split into products within a family.

Each rule id is mapped to a product, or to SHARED (several products in the family emit it)
or MODEL (names the model, not the tool). The mapping is a research proposal, not pack data.
See docs/findings/2026-11-29-product-attribution-within-families.md.

Usage (from the repo root, with DATABASE_URL set):
    python scripts/family_product_split.py 166
"""

import collections
import json
import os
import re
import sys

from sqlalchemy import create_engine, text

RUN = int(sys.argv[1]) if len(sys.argv) > 1 else 166
SHARED, MODEL = "shared", "model"

# (family_id, rule-id regex, label). First match wins; order matters within a family.
MAP = [
    # Copilot. Verified on run 166: 98% of copilot/ PRs are opened by copilot-swe-agent.
    # The 175728472+Copilot noreply co-author email is shared: it appears under the names
    # "Copilot", "copilot-swe-agent[bot]", "Copilot Autofix powered by AI" and "Copilot App",
    # and 300 of 404 repos with the plain "Copilot" co-author have no copilot/ branch.
    ("copilot", r"autofix", "Copilot Autofix"),
    ("copilot", r"^copilot\.swe-agent\.co-author$", SHARED),
    ("copilot", r"(swe-agent|branch\.copilot)", "Copilot coding agent"),
    ("copilot", r"(instructions|project|file\.)", SHARED),
    # Devin / Windsurf
    # .windsurf/ and .windsurfrules are still read by Devin (compatibility): not Windsurf-only.
    ("devin", r"(windsurf-compat|file\.windsurf)", SHARED),
    ("devin", r"(windsurf|cascade)", "Windsurf"),
    ("devin", r".", "Devin"),
    # Google
    ("google-antigravity", r"gemini-2-5", MODEL),
    ("google-antigravity", r"(gemini-code-assist|code-assist-review)", "Gemini Code Assist"),
    ("google-antigravity", r"gemini-cli", "Gemini CLI"),
    ("google-antigravity", r"(gemini-project|gemini-md)", SHARED),
    # Codex. The codex/ branch prefix is not documented by OpenAI (community reports only),
    # and the Codex app also creates branches, so codex/ is not cloud-exclusive.
    ("codex", r"connector-review", "Codex code review"),
    ("codex", r"(connector\.pr-author|task-pr-body)", "Codex cloud"),
    ("codex", r"^codex\.project$", "Codex CLI/app (local)"),
    ("codex", r"gpt-5-2", MODEL),
    ("codex", r".", SHARED),
    # Claude Code. The Claude GitHub App (claude[bot]) is used by the Action and by Claude Code
    # on the web (Auto-fix); 42 of 152 app repos have no Claude workflow. claude/ branches come
    # from the Action, the desktop app and the web app.
    ("claude-code", r"workflows-claude", "Claude Code GitHub Action"),
    ("claude-code", r"baseline\.identity\.claude-(opus|sonnet|haiku|glm|kimi|minimax)", MODEL),
    ("claude-code", r".", SHARED),
    # Cursor. Cursor staff: cloud-agent commits are made under the cursoragent identity; local
    # IDE/CLI commits get a "Made with Cursor" trailer instead. cursor/ is also the IDE worktree
    # prefix, and only 218 of 386 cursor/-branch repos have a cursoragent commit.
    ("cursor", r"(commit-email|cursoragent)", "Cursor cloud agent"),
    ("cursor", r".", SHARED),
    # Rebrands
    # .roo/ and .roorules are read by Zoo Code too (compatibility); the name rule is Roo-only.
    ("zoo-code", r"identity\.roo-code", "Roo Code"),
    ("zoo-code", r".", SHARED),
    ("shelley", r"sketch", "Sketch"),
    ("shelley", r".", "Shelley"),
    ("qoder", r"lingma", "Lingma"),
    ("qoder", r".", "Qoder"),
    ("freebuff", r"commit-email", "Codebuff"),
    ("freebuff", r".", SHARED),
    ("abacus-ai-agent", r"deepagent", "DeepAgent"),
    ("abacus-ai-agent", r"exact-noreply-coauthor", "Abacus AI Agent"),
    ("abacus-ai-agent", r".", SHARED),
    ("kimi-code-cli", r"baseline\.file\.kimi", SHARED),
    ("kimi-code-cli", r".", "Kimi Code CLI"),
    ("deepseek-harness", r"variant", "dsh-superagent"),
    ("deepseek-harness", r".", "DeepSeek Harness"),
]
FAMILIES = sorted({f for f, _, _ in MAP})


def label(family: str, rule_id: str) -> str:
    for fam, pat, lab in MAP:
        if fam == family and re.search(pat, rule_id):
            return lab
    return "UNMAPPED"


def main() -> None:
    pack = json.load(open("packs/2026-11-15.json", encoding="utf-8"))
    # Rule-level table, for the write-up.
    rule_labels = {}
    for r in pack["rules"]:
        if r["family_id"] in FAMILIES and r.get("disposition", "positive") == "positive":
            rule_labels[r["id"]] = label(r["family_id"], r["id"])
    unmapped = [k for k, v in rule_labels.items() if v == "UNMAPPED"]
    assert not unmapped, unmapped

    e = create_engine(os.environ["DATABASE_URL"])
    with e.connect() as c:
        rows = c.execute(
            text(
                "select family_id, repo_id, rule_id, count(*) from detection_evidence "
                "where run_id = :run and family_id = any(:fams) and rule_id is not null "
                "group by family_id, repo_id, rule_id"
            ),
            {"run": RUN, "fams": FAMILIES},
        ).all()

    per_repo = collections.defaultdict(lambda: collections.defaultdict(set))
    rule_repos = collections.Counter()
    for fam, repo, rule_id, _n in rows:
        lab = label(fam, rule_id)
        per_repo[fam][repo].add(lab)
        rule_repos[(fam, rule_id)] += 1

    out = {"run": RUN, "families": {}}
    for fam in FAMILIES:
        repos = per_repo.get(fam, {})
        total = len(repos)
        product_repos = collections.Counter()
        only_shared = only_model = one_product = multi = 0
        for labs in repos.values():
            prods = {x for x in labs if x not in (SHARED, MODEL)}
            for p in prods:
                product_repos[p] += 1
            if len(prods) == 1:
                one_product += 1
            elif len(prods) > 1:
                multi += 1
            elif MODEL in labs and SHARED not in labs:
                only_model += 1
            else:
                only_shared += 1
        out["families"][fam] = {
            "repos": total,
            "one_product": one_product,
            "several_products": multi,
            "shared_only": only_shared,
            "model_only": only_model,
            "repos_per_product": dict(product_repos.most_common()),
            "top_rules": [
                (rid, rule_labels.get(rid, "?"), n)
                for (f, rid), n in rule_repos.most_common()
                if f == fam
            ][:8],
        }
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
