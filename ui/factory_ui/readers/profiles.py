"""The repo profiles (`<factory>/repos/<name>.json`): which GitHub repo each
profile's jobs live in, so a job's PR link points at its own repo.

Only the name and `gh_repo` are read, and each is checked against a closed
pattern before it reaches a URL. A profile that fails to read or parse is
left out: its jobs get no PR link rather than a link into another repo.
GOO-899: with no nous.json at all, NOUS is the helper's built-in profile
(its read_profile), so NOUS jobs link to its repo, DEFAULT_GH_REPO; a
nous.json that does not read is still left out.
"""

from __future__ import annotations

import re
from pathlib import Path

from .. import paths
from . import loads

NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
# owner/repo; neither part starts with "-", and the repo is never "." or "..".
SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/(?!\.\.?$)[A-Za-z0-9._][A-Za-z0-9._-]{0,99}$")
# A job made before profiles names no repo: it is NOUS (the helper's job_repo).
DEFAULT = "nous"
# The `gh_repo` of the helper's built-in NOUS profile (builtin_profile() in
# bin/factory), used when repos/nous.json is missing, as the helper does. A
# contract test runs the helper and keeps the two equal.
DEFAULT_GH_REPO = "goodwiins/NOUS-Research-Assistant"


def _missing(file: Path) -> bool:
    """True only when `file` is not there (the helper's `exists()` check);
    a path that cannot be checked counts as there."""
    try:
        return not file.exists()
    except OSError:
        return False


def read(root: Path) -> dict[str, str]:
    """{profile name: "owner/repo"} for each readable profile, and NOUS's
    built-in repo when there is no nous.json."""
    folder = root / "repos"
    try:
        names = sorted(p.name for p in folder.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        names = []
    except OSError:
        return {}
    out: dict[str, str] = {}
    for file in names:
        name = file[:-5] if file.endswith(".json") else ""
        if not NAME.fullmatch(name):
            continue
        got = paths.safe_read(root, folder / file)
        if got is None or got.truncated:
            continue
        try:
            doc = loads(got.text)
        except ValueError:
            continue
        slug = doc.get("gh_repo") if isinstance(doc, dict) else None
        if isinstance(slug, str) and SLUG.fullmatch(slug) and doc.get("name", name) == name:
            out[name] = slug
    if DEFAULT not in out and _missing(folder / f"{DEFAULT}.json") and SLUG.fullmatch(DEFAULT_GH_REPO):
        out[DEFAULT] = DEFAULT_GH_REPO
    return out


def repo_of(value: object) -> str | None:
    """A job's profile name from its cache `repo` value: DEFAULT when it is
    unset, None when it is not a valid name."""
    if value is None or value == "":
        return DEFAULT
    return value if isinstance(value, str) and NAME.fullmatch(value) else None
