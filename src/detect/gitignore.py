"""Turn `.gitignore` lines into the repository paths they name (known defect D-18).

A `.gitignore` line is a pattern, not a path. `.cursor`, `/.cursor`, `.cursor/`
and `**/.cursor/` all ignore the same folder, and `.cursor/*` ignores its
contents. Each line is normalised to the path candidates a file rule can match,
and every candidate remembers its raw line and a coarse class:

* ``tool_artifact`` -- something nested inside a tool's folder, typically created
  by the tool while it runs (``.claude/worktrees/``, ``.claude/settings.local.json``,
  ``.claude/*.lock``);
* ``instruction_file`` -- an instruction file, top-level (``CLAUDE.md``, ``.cursorrules``)
  or nested (``.github/copilot-instructions.md``);
* ``folder`` -- a bare top-level folder (``.cursor/``), the form multi-tool
  templates carry;
* ``negation`` -- a ``!x`` line: the maintainer names the file to keep it tracked;
* ``pattern`` -- a wildcard with no fixed path (``.claude*``, ``*.md``).

Nothing the pre-D-18 matcher counted is lost (`gitignore_evidence`): every line is
still read as a path, as before, and those matches keep counting. Matches that only
the parser finds are stored with ``normalized_only`` and held out of the headline
until labelling measures them.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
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


def gitignore_lines(text: str) -> tuple[str, ...]:
    """Every line the pre-D-18 matcher read as a path: stripped, not blank, not a comment."""
    return tuple(
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    )


def _line_forms(line: str) -> list[tuple[str, str]]:
    """The path candidates one line names, each with its class (empty for open globs)."""
    negated = line.startswith("!")
    path = line[1:] if negated else line
    while path.startswith("**/"):
        path = path[3:]
    path = path.lstrip("/")
    while "/**/" in path:  # "a/**/b" matches "a/b" (zero folders) and deeper
        path = path.replace("/**/", "/")
    for suffix in ("/**", "/*"):
        if path.endswith(suffix):
            path = path[: -len(suffix)] + "/"
            break
    glob_class: str | None = None
    if _GLOB_CHARS & set(path):
        # "a/b/*.lock": the folders before the first wildcard are a fixed path, and the
        # pattern names things inside them. A wildcard in the first segment names none.
        fixed: list[str] = []
        for segment in path.split("/"):
            if _GLOB_CHARS & set(segment):
                break
            fixed.append(segment)
        if not fixed:
            return []
        path = "/".join(fixed) + "/"
        glob_class = "tool_artifact"
    if not path:
        return []
    # Without a trailing slash a pattern ignores a file *or* a folder; the rule that
    # matches decides which, and the class follows the form.
    forms = (path,) if path.endswith("/") else (path, path + "/")
    if negated:
        return [(form, "negation") for form in forms]
    return [(form, glob_class or _classify(form)) for form in forms]


def line_class(line: str) -> str:
    """The class of a raw line, whichever way it was matched."""
    if line.startswith("!"):
        return "negation"
    forms = _line_forms(line)
    return forms[0][1] if forms else "pattern"


def gitignore_candidates(text: str) -> dict[str, tuple[str, str]]:
    """Map each matchable path candidate to ``(raw line, class)`` of its first line."""

    candidates: dict[str, tuple[str, str]] = {}
    for line in gitignore_lines(text):
        for form, cls in _line_forms(line):
            candidates.setdefault(form, (line, cls))
    return candidates


def gitignore_evidence(text: str, match: Callable[[frozenset[str]], Iterable[Hit]]) -> list[Hit]:
    """Every `.gitignore` hit, tagged with its raw line and class; one hit per (rule, line).

    ``match`` runs the pack's file rules over a set of paths. It runs twice:

    * over the raw lines, read as paths -- exactly what the pre-D-18 matcher did. Those
      (rule, line) pairs keep counting as before, so parsing alone never moves the
      headline, and a line the parser cannot turn into a path (``!/CLAUDE.md``,
      ``.claude*``) or rewrites past a rule (``.cursor/*`` -> ``.cursor/``) loses nothing;
    * over the parsed candidates. A pair found only here (``/.cursor``) is stored with
      ``normalized_only`` and held out of current presence -- the headline -- until
      labelling measures it.

    Every line that names a path gets its own hit, so two lines naming one path
    (``CLAUDE.md`` and ``!CLAUDE.md``) both stay visible.
    """

    lines = gitignore_lines(text)
    if not lines:
        return []
    by_form: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for line in lines:
        for form, cls in _line_forms(line):
            if (line, cls) not in by_form[form]:
                by_form[form].append((line, cls))
    legacy_hits = list(match(frozenset(lines)))
    legacy = {(hit.rule_id, _raw_line(hit)) for hit in legacy_hits}
    legacy_multi = {hit.rule_id for hit in legacy_hits if hit.evidence.get("path") is None}
    parsed_hits = list(match(frozenset(by_form))) if by_form else []

    tagged: list[Hit] = []
    seen: set[tuple[object, str, str]] = set()
    for hit in parsed_hits:
        if hit.evidence.get("path") is None:
            # A rule that needs several paths at once (known defect D-1). If the old
            # matcher found it, its own hit below keeps counting; otherwise it is new.
            if hit.rule_id in legacy_multi:
                continue
            paths = [str(path) for path in hit.evidence.get("paths") or ()]
            line = " + ".join(sorted({by_form[p][0][0] if p in by_form else p for p in paths}))
            cls = by_form[paths[0]][0][1] if paths and paths[0] in by_form else "pattern"
            key = (hit.rule_id, hit.agent, line)
            if key not in seen:
                seen.add(key)
                tagged.append(_held_out(hit, line, cls))
            continue
        path = str(hit.evidence.get("path"))
        for line, cls in by_form.get(path, [(path, _classify(path))]):
            key = (hit.rule_id, hit.agent, line)
            if key in seen:
                continue
            seen.add(key)
            if (hit.rule_id, line) in legacy:
                evidence = {**hit.evidence, "line": line, "gitignore_class": cls}
                tagged.append(replace(hit, evidence=evidence))
                continue
            tagged.append(_held_out(hit, line, cls))
    for hit in legacy_hits:
        # What the old matcher counted and the parsed forms did not reproduce: kept
        # as it was found (the raw line as the path), still counting.
        line = _raw_line(hit)
        key = (hit.rule_id, hit.agent, line)
        if key in seen:
            continue
        seen.add(key)
        first = str(hit.evidence.get("path") or next(iter(hit.evidence.get("paths") or ()), ""))
        evidence = {**hit.evidence, "line": line, "gitignore_class": line_class(first)}
        evidence["raw_line_match"] = True
        tagged.append(replace(hit, evidence=evidence))
    return tagged


def _raw_line(hit: Hit) -> str:
    """The raw line(s) behind a hit of the old matcher, which read each line as a path."""
    path = hit.evidence.get("path")
    if path is not None:
        return str(path)
    return " + ".join(sorted(str(item) for item in hit.evidence.get("paths") or ()))


def _held_out(hit: Hit, line: str, cls: str) -> Hit:
    """A match only the parser finds: stored, but out of the headline until labelled."""
    evidence = {**hit.evidence, "line": line, "gitignore_class": cls, "normalized_only": True}
    metrics = {**hit.metric_eligibility, "current_presence": False, "current_commit_ratio": False}
    return replace(hit, evidence=evidence, metric_eligibility=metrics)
