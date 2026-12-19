from __future__ import annotations

from collections.abc import Mapping

from detect.orchestrator import CHANNELS, SCAN_MODE_FAST, SCAN_MODE_FULL, SCAN_MODES, DetectOptions
from detect.windows import DEFAULT_WINDOW, WINDOW_NUMERIC_MAX

DETECT_SPEC_VERSION = 1
DEFAULT_WINDOWS = {"commits": 100, "prs": 100, "issues": 100}


_UNSET = object()
# Windows a spec may set to null ("Max"); issues keep a fixed numeric window.
MAX_CAPABLE_WINDOWS = frozenset({"commits", "prs", "pr_commits"})


def _window_value(value: object, *, allow_max: bool) -> tuple[bool, int | None]:
    if value is None:
        return allow_max, None
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= WINDOW_NUMERIC_MAX:
        return True, value
    return False, None


def _window_error(key: str, *, allow_max: bool) -> str:
    bound = f"an integer between 1 and {WINDOW_NUMERIC_MAX}"
    return f"{key} must be {bound} or null (max)" if allow_max else f"{key} must be {bound}"


class DetectSpecError(ValueError):
    def __init__(self, errors: list[str], hints: list[str] | None = None) -> None:
        super().__init__("; ".join(errors))
        self.errors = tuple(errors)
        self.hints = tuple(hints or ())


def parse_detect_spec(doc: Mapping[str, object]) -> DetectOptions:
    if not isinstance(doc, Mapping):
        raise DetectSpecError(["detect spec must be an object"])
    errors: list[str] = []
    hints: list[str] = []
    if doc.get("kind") != "detect":
        errors.append("kind must be 'detect'")
    source = doc.get("source_run_id")
    if not isinstance(source, int) or isinstance(source, bool) or source <= 0:
        errors.append("source_run_id must be a positive integer")
        source = 0
    pack_version = doc.get("pack_version")
    if not isinstance(pack_version, str) or not pack_version:
        errors.append("pack_version is required")
        pack_version = ""
    raw_agents = doc.get("agents")
    agents: frozenset[str] | None
    if raw_agents is None:
        agents = None
    elif (
        isinstance(raw_agents, list)
        and raw_agents
        and all(isinstance(agent, str) and agent for agent in raw_agents)
    ):
        agents = frozenset(str(agent) for agent in raw_agents)
    else:
        errors.append("agents must be null or a non-empty list of agent names")
        agents = None
    raw_channels = doc.get("channels")
    if (
        isinstance(raw_channels, list)
        and raw_channels
        and all(isinstance(channel, str) for channel in raw_channels)
    ):
        unknown = sorted({str(channel) for channel in raw_channels} - set(CHANNELS))
        if unknown:
            errors.append(f"unknown channels: {unknown}")
            hints.append(f"channels must be a subset of: {', '.join(CHANNELS)}")
        channels = frozenset(str(channel) for channel in raw_channels)
    else:
        errors.append("channels must be a non-empty list")
        hints.append(f"channels must be a non-empty subset of: {', '.join(CHANNELS)}")
        channels = frozenset()
    limit = doc.get("limit")
    if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0):
        errors.append("limit must be null or a positive integer")
        limit = None
    raw_windows = doc.get("windows")
    windows: dict[str, int | None] = dict(DEFAULT_WINDOWS)
    pr_commits_raw: object = _UNSET
    if isinstance(raw_windows, Mapping):
        for key, default in DEFAULT_WINDOWS.items():
            allow_max = key in MAX_CAPABLE_WINDOWS
            ok, value = _window_value(raw_windows.get(key, default), allow_max=allow_max)
            if ok:
                windows[key] = value
            else:
                errors.append(_window_error(f"windows.{key}", allow_max=allow_max))
        pr_commits_raw = raw_windows.get("pr_commits", _UNSET)
    spec_source = doc.get("source", "api")
    if spec_source not in ("api", "git", "hybrid"):
        errors.append("source must be 'api', 'git' or 'hybrid'")
        spec_source = "api"
    clone_depth: int | None = 100
    clone_keep = False
    raw_clone = doc.get("clone")
    if raw_clone is not None:
        if not isinstance(raw_clone, Mapping):
            errors.append("clone must be an object")
        else:
            ok, depth = _window_value(raw_clone.get("depth", 100), allow_max=True)
            if ok:
                clone_depth = depth
            else:
                errors.append(_window_error("clone.depth", allow_max=True))
            keep = raw_clone.get("keep", False)
            if isinstance(keep, bool):
                clone_keep = keep
            else:
                errors.append("clone.keep must be true or false")
    # Before per-PR depth was its own option, git walked each PR as deep as
    # the clone and the API read 100 commits per PR; an absent value keeps that.
    implied_pr_commits = _implied_pr_commits(str(spec_source), clone_depth)
    pr_commit_depth: int | None = implied_pr_commits
    if pr_commits_raw is not _UNSET:
        ok, value = _window_value(pr_commits_raw, allow_max=True)
        if ok:
            pr_commit_depth = value
        else:
            errors.append(_window_error("windows.pr_commits", allow_max=True))
    scan_mode = doc.get("scan_mode", SCAN_MODE_FULL)
    if scan_mode not in SCAN_MODES:
        errors.append(f"scan_mode must be one of: {', '.join(SCAN_MODES)}")
        scan_mode = SCAN_MODE_FULL
    elif scan_mode == SCAN_MODE_FAST and spec_source != "api":
        errors.append("scan_mode 'fast' applies only to API detection")
        hints.append("Clone detection reads files locally at no API cost; use full mode.")
    if errors:
        raise DetectSpecError(errors, hints)
    return DetectOptions(
        source_run_id=int(source),
        pack_version=str(pack_version),
        agents=agents,
        channels=channels,
        limit=limit,
        windows=windows,
        source=str(spec_source),
        clone_depth=clone_depth,
        clone_keep=clone_keep,
        scan_mode=str(scan_mode),
        pr_commit_depth=pr_commit_depth,
    )


def _implied_pr_commits(source: str, clone_depth: int | None) -> int | None:
    return clone_depth if source in ("git", "hybrid") else DEFAULT_WINDOW


def detect_spec_to_dict(spec: DetectOptions) -> dict:
    doc = {
        "version": DETECT_SPEC_VERSION,
        "kind": "detect",
        "source_run_id": spec.source_run_id,
        "pack_version": spec.pack_version,
        "agents": sorted(spec.agents) if spec.agents is not None else None,
        "channels": [channel for channel in CHANNELS if channel in spec.channels],
        "limit": spec.limit,
        "windows": dict(spec.windows),
        "source": spec.source,
        "clone": {"depth": spec.clone_depth, "keep": spec.clone_keep},
    }
    if spec.pr_commit_depth != _implied_pr_commits(spec.source, spec.clone_depth):
        # Written only when chosen, so older specs (and their hashes) are unchanged.
        doc["windows"]["pr_commits"] = spec.pr_commit_depth
    if spec.scan_mode == SCAN_MODE_FAST:
        # Omitted for full mode so existing specs (and their filter hashes) are unchanged.
        doc["scan_mode"] = SCAN_MODE_FAST
    return doc
