"""Links to a job's GitHub PR and Linear issue.

The server builds each URL from a fixed base (config, or the job's repo
profile) and a value that matched a closed pattern; any other value gets
no link. The page only links URLs that start with https://.

A job's PR lives in its own repo: the PR base comes from the profile the
row's `repo` names. A row without a `repo` key is a job of the default
profile (nous); with no nous.json that is the helper's built-in NOUS repo
(readers.profiles, GOO-899). A row whose `repo` is None (a job only Linear
knows: F list prints no repo) or names no readable profile, an unreadable
nous.json included, gets no PR link, never a link into another repo.
"""

from __future__ import annotations

import re
from typing import Any

from . import config
from .readers import profiles

_PR = re.compile(r"^[1-9][0-9]{0,8}$")
_ISSUE = re.compile(r"^[A-Z][A-Z0-9]{1,9}-[0-9]{1,9}$")


def _repo_url(repo: str | None, repos: dict[str, str]) -> str | None:
    # GOO-891: from the profiles only (profiles.read; GOO-899: NOUS's built-in
    # repo when nous.json is missing, as in the helper); an unreadable
    # profile gives no link rather than another repo's.
    return "https://github.com/" + repos[repo] if repo in repos else None


def _pr(value: Any, repo_url: str | None) -> str | None:
    if repo_url is None or isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    text = str(value)
    return repo_url + "/pull/" + text if _PR.fullmatch(text) else None


def issue_id(value: Any) -> str | None:
    return value if isinstance(value, str) and _ISSUE.fullmatch(value) else None


def add(row: dict[str, Any], repos: dict[str, str] | None = None) -> dict[str, Any]:
    """`row` with `repo_url`, `pr_url` and `linear_url` (None when there is
    no valid value). `repos` is profiles.read(): {name: "owner/repo"}. A row
    with neither `pr` nor `linear` (unreadable, no cache) is unchanged."""
    if "pr" not in row and "linear" not in row:
        return row
    repo = row["repo"] if "repo" in row else profiles.DEFAULT
    repo_url = _repo_url(repo, repos or {})
    issue = issue_id(row.get("linear"))
    return {
        **row,
        "repo_url": repo_url,
        "pr_url": _pr(row.get("pr"), repo_url),
        "linear_url": config.LINEAR_ISSUE_URL + issue if issue else None,
    }
