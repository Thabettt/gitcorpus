"""Turn `.gitignore` lines into the repository paths they name (known defect D-18).

A `.gitignore` line is a pattern, not a path. `.cursor`, `/.cursor`, `.cursor/`
and `**/.cursor/` all ignore the same folder, and `.cursor/*` ignores its
contents. Each line is normalised to the path candidates a file rule can match,
and every candidate remembers its raw line and a coarse class:

* ``tool_artifact`` -- something nested inside a tool's folder, typically created
  by the tool while it runs (``.claude/worktrees/``, ``.claude/settings.local.json``);
* ``instruction_file`` -- an instruction file, top-level (``CLAUDE.md``, ``.cursorrules``)
  or nested (``.github/copilot-instructions.md``);
* ``folder`` -- a bare top-level folder (``.cursor/``), the form multi-tool
  templates carry.

Negations (``!x``) re-include a path, so the file shows up in the tree if it is
committed; they are not ignore evidence. Lines with any other wildcard
(``.claude*``, ``*.md``) name no specific path and are skipped.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    from detect.attribution import Hit

_GLOB_CHARS = frozenset("*?[")


_INSTRUCTION_SUFFIXES = (".md", ".mdc", "rules", "instructions")


def _classify(path: str) -> str:
    stem = path.rstrip("/")
    leaf = stem.rsplit("/", 1)[-1].lower()
    if "/" in stem:
        # Nested instruction files (``.github/copilot-instructions.md``) are not
        # run-time artifacts; everything else nested inside a tool folder is.
        if not path.endswith("/") and leaf.endswith(_INSTRUCTION_SUFFIXES):
            return "instruction_file"
        return "tool_artifact"
    return "folder" if path.endswith("/") else "instruction_file"


def gitignore_candidates(text: str) -> dict[str, tuple[str, str]]:
    """Map each matchable path candidate to ``(raw line, class)``."""

    candidates: dict[str, tuple[str, str]] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("!"):
            continue
        path = line
        while path.startswith("**/"):
            path = path[3:]
        path = path.lstrip("/")
        for suffix in ("/**", "/*"):
            if path.endswith(suffix):
                path = path[: -len(suffix)] + "/"
                break
        if not path or _GLOB_CHARS & set(path):
            continue
        if path.endswith("/"):
            forms = (path,)
        else:
            # Without a trailing slash a pattern ignores a file *or* a folder; the
            # rule that matches decides which, and the class follows the form.
            forms = (path, path + "/")
        for form in forms:
            candidates.setdefault(form, (line, _classify(form)))
    return candidates


def raw_lines(candidates: Mapping[str, tuple[str, str]]) -> frozenset[str]:
    """The raw lines behind the candidates, as the pre-D-18 matcher saw them."""
    return frozenset(line for line, _cls in candidates.values())


def gitignore_hits(
    hits: Iterable[Hit],
    candidates: Mapping[str, tuple[str, str]],
    legacy: frozenset[tuple[object, str]] | None = None,
) -> list[Hit]:
    """Tag gitignore hits with their raw line and class; one hit per (rule, line).

    A line without a trailing slash yields two candidates (``x`` and ``x/``); if a
    rule matches both, they are the same evidence and are kept once.

    ``legacy`` holds the (rule id, raw line) pairs the old matcher found by
    reading each line as a path. A hit outside it was only found because the line
    was parsed as a pattern (``/.cursor``, ``.cursor``): its precision is not yet
    measured, so it is stored with ``normalized_only`` and held out of current
    presence -- the headline -- until labelling decides.
    """

    tagged: list[Hit] = []
    seen: set[tuple[object, str, str]] = set()
    for hit in hits:
        path = str(hit.evidence.get("path") or "")
        line, line_class = candidates.get(path, (path, _classify(path)))
        key = (hit.rule_id, hit.agent, line)
        if key in seen:
            continue
        seen.add(key)
        evidence = {**hit.evidence, "line": line, "gitignore_class": line_class}
        if legacy is not None and (hit.rule_id, line) not in legacy:
            evidence["normalized_only"] = True
            metrics = {**hit.metric_eligibility, "current_presence": False}
            metrics["current_commit_ratio"] = False
            tagged.append(replace(hit, evidence=evidence, metric_eligibility=metrics))
            continue
        tagged.append(replace(hit, evidence=evidence))
    return tagged
