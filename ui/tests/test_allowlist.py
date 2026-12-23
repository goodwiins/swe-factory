"""Acceptance criterion 2: the closed F allowlist."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from conftest import ALL_ROUTES, PKG_ROOT, Factory, Running
from factory_ui import runner

FORBIDDEN = [
    "active",
    "stats",
    "gc",
    "show",
    "set",
    "verify-mode",
    "parallel",
    "slot",
    "claim",
]

HOSTILE = [
    "/api/health?cmd=list",
    "/api/health?refresh=1;list",
    "/api/health?refresh=1&&stats",
    "/api/budget?refresh=1&cmd=gc",
    "/api/health/list",
    "/api/health;list",
    "/api/health&&list",
    "/api/health$(list)",
    "/api/health%24%28list%29",
    "/api/budget?--apply",
    "/api/budget/--apply",
    "/api/gc?--apply",
    "/api/list",
    "/api/stats",
    "/api/show",
    "/api/jobs/2026-01-01-example-active?cmd=show",
    "/api/jobs/%3Blist",
    "/api/jobs/%26%26list",
    "/api/jobs/%2524%2528list%2529",
    "/api/verifier?mode=gate",
    "/api/parallel?cmd=slot",
    "/api/doctor",
    "/api/verify-mode",
    "/api/claim",
    "/%2e%2e/bin/factory",
    "/static/..%2fbin%2ffactory",
]


# The four fixed argvs after the helper's path (GOO-886: list's JSON form,
# and the constants the UI no longer copies).
ARGVS = {
    "doctor": ("--read-only", "doctor"),
    "budget": ("--read-only", "budget"),
    "list": ("--read-only", "list", "--json"),
    "constants": ("--read-only", "constants"),
}


def test_allowed_has_exactly_doctor_budget_list_and_constants() -> None:
    assert runner.ALLOWED == ARGVS
    for argv in runner.ALLOWED.values():
        assert isinstance(argv, tuple)
        assert argv[0] == "--read-only"


@pytest.mark.parametrize("name", sorted(ARGVS))
def test_every_child_argv_passes_read_only(name: str, factory: Factory) -> None:
    fbin = str(factory.root / "bin" / "factory")
    assert runner.argv_for(name, factory.root) == (fbin, *ARGVS[name])
    runner.run(name, root=factory.root)
    (call,) = factory.calls()
    assert call["argv"] == [fbin, *ARGVS[name]]
    assert call["read_only"] is True


@pytest.mark.parametrize("name", FORBIDDEN)
def test_run_refuses_other_commands(name: str, factory: Factory) -> None:
    with pytest.raises(ValueError):
        runner.run(name, root=factory.root)
    assert factory.calls() == []


def test_routes_and_hostile_urls_spawn_only_the_four_argvs(running: Running) -> None:
    for path in ALL_ROUTES + HOSTILE:
        running.get(path)
    for path in ("/api/health?refresh=1", "/api/budget?refresh=1"):
        running.get(path)
    argvs = {tuple(c["argv"]) for c in running.factory.calls()}
    fbin = str(running.factory.root / "bin" / "factory")
    assert argvs == {(fbin, *argv) for argv in ARGVS.values()}


@pytest.mark.parametrize(("slug", "kind", "job"), [
    ("o/r\nx", "job", "1"), ("o/r", "job", "1 2"), ("o/r", "jobs", "1"),
    ("o/r", "annotations", "1;rm"), ("o/r", "job", "0x1"), ("o/r", "job", "\uff11"),
])
def test_gh_api_argv_refuses_anything_but_the_two_reads(slug: str, kind: str, job: str) -> None:
    with pytest.raises(ValueError):
        runner.gh_api_argv("gh", slug, kind, job)


@pytest.mark.parametrize("kind", ["annotations", "job"])
def test_gh_api_argv_returns_only_the_two_read_shapes(kind: str) -> None:
    argv = runner.gh_api_argv("gh", "o/r", kind, "123")
    assert len(argv) == 3
    assert argv[1] == "api"
    assert argv[2].startswith("repos/")
    assert argv[2].endswith("/annotations?per_page=100") or re.search(r"/actions/jobs/[0-9]+$", argv[2])


def _modules() -> list[Path]:
    return sorted((PKG_ROOT / "factory_ui").rglob("*.py"))


def test_subprocess_only_in_runner_and_no_shell() -> None:
    importers = set()
    for path in _modules():
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                names = []
            if any(n.split(".")[0] == "subprocess" for n in names):
                importers.add(path.name)
            if isinstance(node, ast.keyword) and node.arg == "shell":
                assert not (
                    isinstance(node.value, ast.Constant) and node.value.value is True
                ), f"shell=True in {path}"
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if node.value.id == "os":
                    assert node.attr not in ("system", "popen"), f"os.{node.attr}"
                    assert not node.attr.startswith("exec"), f"os.{node.attr}"
                    assert not node.attr.startswith("spawn"), f"os.{node.attr}"
    assert importers == {"runner.py"}
