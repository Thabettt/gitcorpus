"""Detection depth windows: how many commits, PRs and commits per PR a run reads.

A window is a positive integer or ``None``. ``None`` is "Max": no cap, read
everything the source holds. Specs store it as JSON ``null``; the form takes
the word ``max``.
"""

from __future__ import annotations

# A window value: a positive count, or None for "Max" (everything).
Window = int | None

DEFAULT_WINDOW = 100
# Largest explicit count a form or spec may name; anything beyond is "Max".
WINDOW_NUMERIC_MAX = 100_000
# GitHub's GraphQL connections return at most 100 nodes per page.
GRAPHQL_PAGE_SIZE = 100
# git's own "infinite" depth (INFINITE_DEPTH in git's source): `fetch --depth`
# at this value deepens to full history, and as a walk limit it never binds.
GIT_INFINITE_DEPTH = 2_147_483_647
MAX_WORD = "max"


def git_depth(value: Window) -> int:
    """A window as the integer git and the local walkers expect."""
    return GIT_INFINITE_DEPTH if value is None else int(value)


def is_unbounded(value: object) -> bool:
    return value is None or (isinstance(value, int) and value >= GIT_INFINITE_DEPTH)


def window_label(value: object) -> str:
    """``"all"`` for Max, the count otherwise — for notes and page text."""
    return "all" if is_unbounded(value) else str(value)


def window_span(value: object, lead: str) -> str:
    """``"last 100"`` style phrase, or ``"all"`` for Max (e.g. "window: all commits")."""
    return "all" if is_unbounded(value) else f"{lead} {value}"


def first_page_size(limit: Window, page_size: int = GRAPHQL_PAGE_SIZE) -> int:
    """First request size for a paged GraphQL read capped at ``limit``."""
    return page_size if limit is None else max(1, min(page_size, int(limit)))


def parse_window_text(raw: str | None, *, default: Window = DEFAULT_WINDOW) -> Window | str:
    """Form text → window. Blank keeps ``default``; ``max`` → None.

    Returns the original text when it is neither, so the caller can report it.
    """
    text = (raw or "").strip()
    if not text:
        return default
    if text.lower() in (MAX_WORD, "all"):
        return None
    if text.isdigit():
        return int(text)
    return text
