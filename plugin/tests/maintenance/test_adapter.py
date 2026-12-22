"""Maintenance adapter tests use a fake HTTP client and disposable directories."""

from __future__ import annotations

import argparse
import json
import urllib.request
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import pytest
from agent_ops.maintenance import cli as maintenance_cli
from agent_ops.maintenance.core import digest, finding_id
from agent_ops.maintenance.github import GitHub
from agent_ops.maintenance.http import _OPENER as HTTP_OPENER
from agent_ops.maintenance.http import HttpResponse, SourceError
from agent_ops.maintenance.locks import parse_locks
from agent_ops.maintenance.paths import Roots, state_path
from agent_ops.maintenance.registries import stable_version, version_order
from agent_ops.maintenance.service import RunOptions, acknowledge, run_repo
from agent_ops.maintenance.service import load_config_file as load_config
from agent_ops.maintenance.store import load_state

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.maintenance.service import RepoReport

REPO = "example-org/example-binding"
UPSTREAM = "binding/binding"
REPO_ID = "example-binding"
SHA = "a" * 40
OLD = "b" * 40
NOW = datetime(2026, 12, 16, tzinfo=UTC)
API = "https://api.github.com"
OSV = "https://api.osv.dev/v1/query"
CARGO = """
[[package]]
name = "binding"
version = "9.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"

[[package]]
name = "pyo3"
version = "0.22.0"
source = "registry+https://github.com/rust-lang/crates.io-index"

[[package]]
name = "local"
version = "0.1.0"

[[package]]
name = "gitdep"
version = "1.0.0"
source = "git+https://github.com/example/gitdep?rev=abc"
"""
UV = """
[[package]]
name = "maturin"
version = "1.7.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "app"
version = "0.1.0"
source = { virtual = "." }
"""
CONFIG = """
schema_version = 1
repo = "example-org/example-binding"
branch = "master"

[issues]
enabled = true

[[upstream]]
repo = "binding/binding"
branch = "master"
release_channel = "stable"

[dependencies]
lockfiles = ["Cargo.lock", "uv.lock"]
updates = ["crates.io:binding", "crates.io:pyo3", "PyPI:maturin"]
advisory_source = "osv"

[ci]
workflows = ["ci.yml", "api-matrix.yml"]
grace_seconds = 21600
"""


class FakeHttp:
    """Queue of scripted responses. The last response for a key repeats."""

    def __init__(self) -> None:
        self.queues: dict[tuple[str, str, bytes], list[HttpResponse]] = {}
        self.calls: list[tuple[str, str, bytes | None]] = []

    def add(
        self, method: str, url: str, response: HttpResponse, *, body: bytes = b""
    ) -> None:
        self.queues.setdefault((method, url, body), []).append(response)

    def replace(
        self, method: str, url: str, responses: list[HttpResponse], *, body: bytes = b""
    ) -> None:
        self.queues[(method, url, body)] = list(responses)

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None = None,
    ) -> HttpResponse:
        self.calls.append((method, url, body))
        queue = self.queues.get((method, url, body or b""))
        if not queue:
            return HttpResponse(500, {}, b"missing")
        if len(queue) == 1:
            return queue[0]
        return queue.pop(0)


def _json(
    payload: object, *, link: str | None = None, status: int = 200
) -> HttpResponse:
    headers = {} if link is None else {"link": f'<{link}>; rel="next"'}
    return HttpResponse(status, headers, json.dumps(payload).encode())


def _raw(text: str) -> HttpResponse:
    return HttpResponse(200, {}, text.encode())


def _issue(node: str, number: int, title: str, updated: str) -> dict[str, object]:
    return {
        "assignees": [],
        "body": "",
        "labels": [],
        "milestone": None,
        "node_id": node,
        "number": number,
        "state": "open",
        "title": title,
        "updated_at": updated,
    }


def _osv_body(ecosystem: str, name: str, version: str) -> bytes:
    payload = {"package": {"ecosystem": ecosystem, "name": name}, "version": version}
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()


def _roots(tmp: Path) -> Roots:
    roots = Roots(tmp / "config", tmp / "state")
    roots.config_dir.mkdir(parents=True)
    (roots.config_dir / f"{REPO_ID}.toml").write_text(CONFIG, encoding="utf-8")
    return roots


def _runs(workflow_runs: list[object]) -> HttpResponse:
    return _json({"workflow_runs": workflow_runs})


def _run(
    sha: str, event: str, number: int, attempt: int, conclusion: str | None
) -> dict[str, object]:
    return {
        "conclusion": conclusion,
        "event": event,
        "head_sha": sha,
        "run_attempt": attempt,
        "run_number": number,
        "status": "completed",
    }


def _script(*, advisory: bool = True) -> FakeHttp:
    http = FakeHttp()
    committed = {"commit": {"committer": {"date": "2026-12-15T00:00:00Z"}}, "sha": SHA}
    http.add("GET", f"{API}/repos/{REPO}/branches/master", _json({"commit": committed}))
    upstream = {
        "commit": {"committer": {"date": "2026-12-15T00:00:00Z"}},
        "sha": "c" * 40,
    }
    http.add(
        "GET", f"{API}/repos/{UPSTREAM}/branches/master", _json({"commit": upstream})
    )
    http.add("GET", f"{API}/repos/{UPSTREAM}/releases?per_page=30", _json([]))
    http.add(
        "GET",
        f"{API}/repos/{REPO}/issues?state=open&per_page=100",
        _json([_issue("N1", 1, "Report", "2026-12-01T00:00:00Z")]),
    )
    http.add("GET", f"{API}/repos/{REPO}/contents/Cargo.lock?ref={SHA}", _raw(CARGO))
    http.add("GET", f"{API}/repos/{REPO}/contents/uv.lock?ref={SHA}", _raw(UV))
    http.add(
        "GET",
        f"{API}/repos/{REPO}/actions/workflows/ci.yml/runs?head_sha={SHA}&event=push&per_page=100",
        _runs(
            [
                _run(OLD, "push", 9, 1, "success"),
                _run(SHA, "pull_request", 10, 1, "success"),
                _run(SHA, "push", 8, 1, "success"),
                _run(SHA, "push", 8, 2, "failure"),
            ]
        ),
    )
    http.add(
        "GET",
        f"{API}/repos/{REPO}/actions/workflows/api-matrix.yml/runs?head_sha={SHA}&event=push&per_page=100",
        _runs([_run(SHA, "push", 3, 1, "success")]),
    )
    http.add(
        "GET",
        "https://crates.io/api/v1/crates/binding",
        _json(
            {
                "versions": [
                    {"num": "9.0.0", "yanked": False},
                    {"num": "9.1.0", "yanked": False},
                ]
            }
        ),
    )
    http.add(
        "GET",
        "https://crates.io/api/v1/crates/pyo3",
        _json({"versions": [{"num": "0.22.0", "yanked": False}]}),
    )
    http.add(
        "GET",
        "https://pypi.org/pypi/maturin/json",
        _json(
            {"releases": {"1.7.0": [{"yanked": False}], "1.8.0": [{"yanked": False}]}}
        ),
    )
    vuln = [{"id": "RUSTSEC-2026-0001", "modified": "2026-12-01T00:00:00Z"}]
    http.add(
        "POST",
        OSV,
        _json({"vulns": vuln} if advisory else {}),
        body=_osv_body("crates.io", "binding", "9.0.0"),
    )
    http.add("POST", OSV, _json({}), body=_osv_body("crates.io", "pyo3", "0.22.0"))
    http.add("POST", OSV, _json({}), body=_osv_body("PyPI", "maturin", "1.7.0"))
    return http


def _check(roots: Roots, http: FakeHttp, *, dry_run: bool = False) -> RepoReport:
    config = load_config(roots.config_dir / f"{REPO_ID}.toml")
    return run_repo(
        config,
        RunOptions(roots=roots, http=http, token=None, now=NOW, dry_run=dry_run),
    )


def _kinds(report: RepoReport) -> set[tuple[str, str]]:
    return {(item.kind, item.subject) for item in report.findings}


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    maintenance_cli.configure_parser(sub.add_parser("maintenance"))
    return parser.parse_args(argv)


def test_dry_run_does_not_write(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    http = _script()
    preview = _check(roots, http, dry_run=True)
    assert preview.dry_run
    assert preview.sha == SHA
    assert not state_path(roots, REPO_ID).exists()
    saved = _check(roots, http)
    raw = state_path(roots, REPO_ID).read_bytes()
    http.replace(
        "GET",
        f"{API}/repos/{REPO}/issues?state=open&per_page=100",
        [
            _json(
                [
                    _issue("N1", 1, "Report", "2026-12-01T00:00:00Z"),
                    _issue("N2", 2, "New", "2026-12-02T00:00:00Z"),
                ]
            )
        ],
    )
    again = _check(roots, http, dry_run=True)
    assert state_path(roots, REPO_ID).read_bytes() == raw
    assert ("issue", "N2") in _kinds(again)
    assert ("issue", "N2") not in _kinds(saved)


def test_replay_makes_no_model_call(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    http = _script()
    first = _check(roots, http)
    second = _check(roots, http)
    assert first.findings == second.findings
    assert first.incomplete == ()
    hosts = {urlparse(url).hostname for _method, url, _body in http.calls}
    assert hosts == {"api.github.com", "api.osv.dev", "crates.io", "pypi.org"}


def test_issue_lifecycle_new_edited_reopened_and_stale_ack(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    http = _script(advisory=False)
    issues = f"{API}/repos/{REPO}/issues?state=open&per_page=100"
    opened = _check(roots, http)
    issue = next(item for item in opened.findings if item.kind == "issue")
    assert issue.status == "open"
    assert issue.actionable
    issue_id = _finding(opened, "N1")
    acknowledged = acknowledge(REPO_ID, issue_id, issue.revision, roots=roots)
    assert acknowledged.status == "acked"
    same = _check(roots, http)
    assert (
        next(item for item in same.findings if item.subject == "N1").status == "acked"
    )
    http.replace(
        "GET", issues, [_json([_issue("N1", 1, "Edited", "2026-12-02T00:00:00Z")])]
    )
    edited = _check(roots, http)
    edited_issue = next(item for item in edited.findings if item.subject == "N1")
    assert edited_issue.status == "open"
    assert edited_issue.revision != issue.revision
    before = state_path(roots, REPO_ID).read_bytes()
    with pytest.raises(ValueError, match="acknowledgement must match"):
        acknowledge(REPO_ID, issue_id, issue.revision, roots=roots)
    assert state_path(roots, REPO_ID).read_bytes() == before
    acknowledge(REPO_ID, issue_id, edited_issue.revision, roots=roots)
    http.replace("GET", issues, [_json([])])
    http.add(
        "GET",
        f"{API}/repos/{REPO}/issues/1",
        _json({"node_id": "N1", "number": 1, "state": "closed"}),
    )
    closed = _check(roots, http)
    assert ("issue", "N1") not in _kinds(closed)
    closed_state = load_state(state_path(roots, REPO_ID), REPO_ID)
    assert closed_state is not None
    assert closed_state.issues["N1"].open is False
    http.replace(
        "GET", issues, [_json([_issue("N1", 1, "Edited", "2026-12-02T00:00:00Z")])]
    )
    reopened = _check(roots, http)
    again = next(item for item in reopened.findings if item.subject == "N1")
    assert again.status == "open"
    assert again.revision != edited_issue.revision


def _finding(report: RepoReport, subject: str) -> str:
    item = next(row for row in report.findings if row.subject == subject)
    return finding_id(report.repo_id, item.kind, item.subject)


def test_github_outage_keeps_issue_state(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    http = _script(advisory=False)
    _check(roots, http)
    before = load_state(state_path(roots, REPO_ID), REPO_ID)
    http.replace(
        "GET",
        f"{API}/repos/{REPO}/issues?state=open&per_page=100",
        [HttpResponse(503, {}, b"down")],
    )
    report = _check(roots, http)
    after = load_state(state_path(roots, REPO_ID), REPO_ID)
    assert before is not None
    assert after is not None
    assert after.issues == before.issues
    assert "issues" in report.incomplete
    assert ("issue", "N1") in _kinds(report)


def test_osv_outage_keeps_advisory(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    http = _script()
    first = _check(roots, http)
    assert ("advisory", "crates.io:binding:RUSTSEC-2026-0001") in _kinds(first)
    http.replace(
        "POST",
        OSV,
        [HttpResponse(503, {}, b"down")],
        body=_osv_body("crates.io", "binding", "9.0.0"),
    )
    second = _check(roots, http)
    assert "advisories" in second.incomplete
    assert ("advisory", "crates.io:binding:RUSTSEC-2026-0001") in _kinds(second)


def test_advisory_on_unchanged_locks(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    http = _script(advisory=False)
    quiet = _check(roots, http)
    assert quiet.sha == SHA
    assert not any(item.kind == "advisory" for item in quiet.findings)
    http.replace(
        "POST",
        OSV,
        [
            _json(
                {
                    "vulns": [
                        {"id": "RUSTSEC-2026-0001", "modified": "2026-12-01T00:00:00Z"}
                    ]
                }
            )
        ],
        body=_osv_body("crates.io", "binding", "9.0.0"),
    )
    found = _check(roots, http)
    assert found.sha == SHA
    advisory = next(item for item in found.findings if item.kind == "advisory")
    assert advisory.subject == "crates.io:binding:RUSTSEC-2026-0001"
    assert advisory.evidence_ref == "osv:RUSTSEC-2026-0001"
    assert advisory.actionable


def test_red_ci_on_current_sha(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    report = _check(roots, _script(advisory=False))
    failure = next(item for item in report.findings if item.kind == "ci-failure")
    assert failure.subject == "ci.yml"
    assert failure.evidence_ref == f"github:{REPO}/actions/ci.yml"
    assert not any(item.kind == "ci-missing" for item in report.findings)
    assert not any(
        item.subject == "api-matrix.yml" and item.kind.startswith("ci-")
        for item in report.findings
    )

    assert failure.revision == digest(SHA, 8, 2, "failure")


def test_missing_issue_404_stays_open(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    http = _script(advisory=False)
    _check(roots, http)
    http.replace(
        "GET", f"{API}/repos/{REPO}/issues?state=open&per_page=100", [_json([])]
    )
    http.add("GET", f"{API}/repos/{REPO}/issues/1", HttpResponse(404, {}, b"missing"))
    report = _check(roots, http)
    state = load_state(state_path(roots, REPO_ID), REPO_ID)
    assert state is not None
    assert state.issues["N1"].open
    assert ("issue", "N1") in _kinds(report)
    assert "issues" not in report.incomplete


def test_open_lookup_keeps_the_poll_incomplete(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    http = _script(advisory=False)
    _check(roots, http)
    before = load_state(state_path(roots, REPO_ID), REPO_ID)
    http.replace(
        "GET", f"{API}/repos/{REPO}/issues?state=open&per_page=100", [_json([])]
    )
    http.add(
        "GET",
        f"{API}/repos/{REPO}/issues/1",
        _json({"node_id": "N1", "number": 1, "state": "open"}),
    )
    report = _check(roots, http)
    state = load_state(state_path(roots, REPO_ID), REPO_ID)
    assert before is not None
    assert state is not None
    assert state.issues == before.issues
    assert "issues" in report.incomplete


def test_cli_run_status_ack(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    roots = _roots(tmp_path)
    http = _script(advisory=False)
    code = maintenance_cli.cmd_args(
        _parse(["maintenance", "run", "--repo", REPO_ID, "--json"]),
        http=http,
        now=NOW,
        roots=roots,
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    finding = next(
        item for item in payload["repos"][0]["findings"] if item["kind"] == "issue"
    )
    assert (
        maintenance_cli.cmd_args(
            _parse(["maintenance", "status", "--repo", REPO_ID]),
            http=http,
            now=NOW,
            roots=roots,
        )
        == 2
    )
    status = maintenance_cli.cmd_args(
        _parse(["maintenance", "status", "--repo", REPO_ID, "--json"]),
        http=http,
        now=NOW,
        roots=roots,
    )
    assert status == 0
    assert json.loads(capsys.readouterr().out)["repo_id"] == REPO_ID
    assert (
        maintenance_cli.cmd_args(
            _parse(
                [
                    "maintenance",
                    "ack",
                    "--repo",
                    REPO_ID,
                    "--finding",
                    finding["id"],
                    "--revision",
                    "stale",
                ]
            ),
            http=http,
            now=NOW,
            roots=roots,
        )
        == 2
    )
    assert (
        maintenance_cli.cmd_args(
            _parse(
                [
                    "maintenance",
                    "ack",
                    "--repo",
                    REPO_ID,
                    "--finding",
                    finding["id"],
                    "--revision",
                    finding["revision"],
                ]
            ),
            http=http,
            now=NOW,
            roots=roots,
        )
        == 0
    )
    _ = capsys.readouterr()
    maintenance_cli.cmd_args(
        _parse(["maintenance", "status", "--repo", REPO_ID, "--json"]),
        http=http,
        now=NOW,
        roots=roots,
    )
    stored = json.loads(capsys.readouterr().out)
    assert stored["findings"][finding["id"]]["status"] == "acked"
    assert stored["issues"]["N1"]["reviewed_revision"] == finding["revision"]


def test_rejects_foreign_state(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    roots = _roots(tmp_path)
    path = state_path(roots, REPO_ID)
    path.parent.mkdir(parents=True)
    path.write_text('{"schema_version": 2}\n', encoding="utf-8")
    raw = path.read_bytes()
    code = maintenance_cli.cmd_args(
        _parse(["maintenance", "run", "--repo", REPO_ID, "--json"]),
        http=_script(advisory=False),
        now=NOW,
        roots=roots,
    )
    assert code == 2
    assert path.read_bytes() == raw
    assert "agent-ops:" in capsys.readouterr().err


def test_version_order() -> None:
    assert version_order("crates.io", "1.0.0", "1.0.0-alpha") > 0
    assert version_order("crates.io", "1.0", "1.0.0") == 0
    assert version_order("PyPI", "1.0.0", "1.0.0a1") > 0
    assert version_order("PyPI", "1.0", "1.0.0") == 0
    assert version_order("PyPI", "1.0.0.post1", "1.0.0") > 0
    assert version_order("PyPI", "1.0.post1", "1.0.0") > 0
    assert stable_version("crates.io", "1.0.0")
    assert not stable_version("crates.io", "1.0.0-alpha.1")
    assert not stable_version("PyPI", "1.0.0a1")


def test_git_dependency_is_a_coverage_gap() -> None:
    parsed = parse_locks({"Cargo.lock": CARGO, "uv.lock": UV})
    assert "cargo:git+https://github.com/example/gitdep?rev=abc" in parsed.gaps
    assert not any(row.package.name == "local" for row in parsed.locked)


def test_issue_pages_are_fetched_once() -> None:
    http = FakeHttp()
    first = f"{API}/repos/{REPO}/issues?state=open&per_page=100"
    second = f"{API}/repos/{REPO}/issues?page=2"
    http.add(
        "GET",
        first,
        _json([_issue("N1", 1, "Report", "2026-12-01T00:00:00Z")], link=second),
    )
    http.add("GET", second, _json([]))
    found = GitHub(http, "secret-token").open_issues(REPO)
    assert [url for _method, url, _body in http.calls] == [first, second]
    assert found[0].node_id == "N1"
    assert all("secret-token" not in url for _method, url, _body in http.calls)


def _kept(report: RepoReport, kinds: set[str]) -> set[tuple[str, str, str]]:
    return {
        (item.kind, item.subject, item.revision)
        for item in report.findings
        if item.kind in kinds
    }


def test_release_finding_survives_an_unchanged_poll(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    http = _script(advisory=False)
    assert not any(
        item.kind == "upstream-release" for item in _check(roots, http).findings
    )
    branch = f"{API}/repos/{UPSTREAM}/branches/master"
    releases = f"{API}/repos/{UPSTREAM}/releases?per_page=30"
    tag = f"{API}/repos/{UPSTREAM}/git/ref/tags/v9.1.0"
    tip = {"commit": {"committer": {"date": "2026-12-15T00:00:00Z"}}, "sha": "c" * 40}
    http.replace("GET", branch, [_json({"commit": tip})])
    http.replace(
        "GET",
        releases,
        [_json([{"draft": False, "id": 9, "prerelease": False, "tag_name": "v9.1.0"}])],
    )
    http.add("GET", tag, _json({"object": {"sha": "e" * 40, "type": "commit"}}))
    released = _check(roots, http)
    assert ("upstream-release", UPSTREAM) in _kinds(released)
    again = _check(roots, http)
    assert _kept(released, {"upstream-release"}) == _kept(again, {"upstream-release"})
    moved = {
        "commit": {"committer": {"date": "2026-12-15T00:00:00Z"}},
        "sha": "d" * 40,
    }
    http.replace("GET", branch, [_json({"commit": moved})])
    follow = _check(roots, http)
    assert ("upstream-branch", f"{UPSTREAM}:master") in _kinds(follow)
    assert _kept(released, {"upstream-release"}) == _kept(follow, {"upstream-release"})


def test_unreadable_lock_keeps_dependency_findings(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    http = _script()
    first = _check(roots, http)
    cargo = f"{API}/repos/{REPO}/contents/Cargo.lock?ref={SHA}"
    http.replace("GET", cargo, [_raw("not = toml [[[")])
    second = _check(roots, http)
    assert {"locks", "dependencies", "advisories"} <= set(second.incomplete)
    kept = {"dependency-update", "advisory", "coverage-gap"}
    assert _kept(first, kept) == _kept(second, kept)


def test_removed_workflow_drops_its_finding(tmp_path: Path) -> None:
    roots = _roots(tmp_path)
    http = _script(advisory=False)
    first = _check(roots, http)
    assert ("ci-failure", "ci.yml") in _kinds(first)
    text = CONFIG.replace(
        'workflows = ["ci.yml", "api-matrix.yml"]',
        'workflows = ["api-matrix.yml"]',
    )
    (roots.config_dir / f"{REPO_ID}.toml").write_text(text, encoding="utf-8")
    second = _check(roots, http)
    assert ("ci-failure", "ci.yml") not in _kinds(second)


def test_repo_id_cannot_escape_the_state_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    roots = _roots(tmp_path)
    code = maintenance_cli.cmd_args(
        _parse(["maintenance", "status", "--repo", "../escaped", "--json"]),
        http=FakeHttp(),
        now=NOW,
        roots=roots,
    )
    assert code == 2
    assert "agent-ops:" in capsys.readouterr().err
    assert not (tmp_path / "escaped.toml").exists()
    assert not list(tmp_path.rglob("escaped.json"))


def test_issue_page_link_must_stay_on_github() -> None:
    http = FakeHttp()
    first = f"{API}/repos/{REPO}/issues?state=open&per_page=100"
    http.add(
        "GET",
        first,
        _json(
            [_issue("N1", 1, "Report", "2026-12-01T00:00:00Z")],
            link="https://evil.example/steal",
        ),
    )
    with pytest.raises(SourceError, match="github page host"):
        GitHub(http, "secret-token").open_issues(REPO)
    assert [url for _method, url, _body in http.calls] == [first]


def test_urllib_client_does_not_follow_redirects() -> None:
    assert not any(
        isinstance(handler, urllib.request.HTTPRedirectHandler)
        for handler in HTTP_OPENER.handlers
    )
