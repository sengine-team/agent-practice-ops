"""Replay maintenance observations using only in-memory fixtures."""

from __future__ import annotations

from dataclasses import replace

import pytest
from agent_ops.maintenance import core


def pilot_config(**overrides: object) -> dict[str, object]:
    return {
        "schema_version": 1,
        "repo": "example-org/example-binding",
        "branch": "master",
        "issues": {"enabled": True},
        "upstream": [
            {"repo": "binding/binding", "branch": "master", "release_channel": "stable"}
        ],
        "dependencies": {
            "lockfiles": ["Cargo.lock", "uv.lock"],
            "updates": ["crates.io:binding", "crates.io:pyo3", "PyPI:maturin"],
            "advisory_source": "osv",
        },
        "ci": {"workflows": ["ci.yml", "api-matrix.yml"], "grace_seconds": 21600},
        **overrides,
    }


def test_pilot_config_and_disabled_checks() -> None:
    config = core.validate_config("example-binding", pilot_config())
    assert config.repo == "example-org/example-binding"
    assert config.branch == "master"
    assert config.issues_enabled
    assert config.upstream == (core.Upstream("binding/binding", "master"),)
    assert config.lockfiles == ("Cargo.lock", "uv.lock")
    assert config.updates[-1] == core.Package("PyPI", "maturin")
    assert config.workflows == ("ci.yml", "api-matrix.yml")
    assert config.grace_seconds == 21600
    disabled = core.validate_config(
        "empty",
        pilot_config(
            issues={"enabled": False},
            upstream=[],
            dependencies={"lockfiles": [], "updates": [], "advisory_source": "osv"},
            ci={"workflows": [], "grace_seconds": 0},
        ),
    )
    assert not disabled.issues_enabled
    assert disabled.upstream == disabled.workflows == disabled.lockfiles == ()


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"schema_version": True}, "schema_version"),
        ({"schema_version": 2}, "schema_version"),
        ({"credential": "unexpected"}, "config"),
        ({"repo": "https://github.com/a/b"}, "owner/name"),
        ({"repo": "a/.."}, "owner/name"),
        ({"branch": "topic/../invalid"}, "branch"),
        ({"branch": "feature/new?"}, "branch"),
        ({"issues": {"enabled": "false"}}, "boolean"),
        ({"issues": {"enabled": True, "extra": True}}, "issues"),
        (
            {
                "upstream": [
                    {"repo": "a/b", "branch": "master", "release_channel": "beta"}
                ]
            },
            "release_channel",
        ),
        ({"ci": {"workflows": ["ci.yml", "ci.yml"], "grace_seconds": 2}}, "duplicates"),
        ({"ci": {"workflows": [], "grace_seconds": True}}, "grace_seconds"),
        ({"ci": {"workflows": [], "grace_seconds": -1}}, "grace_seconds"),
    ],
)
def test_config_rejects_invalid_values(
    overrides: dict[str, object], error: str
) -> None:
    with pytest.raises(ValueError, match=error):
        core.validate_config("pilot", pilot_config(**overrides))


@pytest.mark.parametrize(
    "path", ["/Cargo.lock", "../Cargo.lock", "a/../lock", "a//lock", "C:\\uv.lock"]
)
def test_config_rejects_noncanonical_lockfile_paths(path: str) -> None:
    dependencies = {"lockfiles": [path], "updates": [], "advisory_source": "osv"}
    with pytest.raises(ValueError, match="repo-relative"):
        core.validate_config("pilot", pilot_config(dependencies=dependencies))


def test_config_rejects_missing_section_and_normalized_duplicates() -> None:
    with pytest.raises(ValueError, match="repo ID"):
        core.validate_config("../pilot", pilot_config())
    raw = pilot_config()
    del raw["upstream"]
    with pytest.raises(ValueError, match="upstream"):
        core.validate_config("pilot", raw)
    dependencies = {
        "lockfiles": ["uv.lock"],
        "updates": ["PyPI:My_Package", "PyPI:my-package"],
        "advisory_source": "osv",
    }
    with pytest.raises(ValueError, match="duplicates"):
        core.validate_config("pilot", pilot_config(dependencies=dependencies))
    upstream = {"repo": "a/b", "branch": "master", "release_channel": "stable"}
    with pytest.raises(ValueError, match="duplicates"):
        core.validate_config(
            "pilot", pilot_config(upstream=[upstream, upstream | {"repo": "A/B"}])
        )


ISSUE = core.Issue(
    node_id="I_1",
    number=1,
    updated_at="2026-12-16T00:00:00Z",
    title="First issue",
    labels=("docs", "bug"),
    assignees=("b", "a"),
)


def test_issue_baseline_replay_edit_and_acknowledgement() -> None:
    pr = replace(ISSUE, node_id="P_2", number=2, pull_request=True)
    initial = core.reconcile_issues({}, (pr, ISSUE), observed_at="first")
    assert set(initial) == {ISSUE.node_id}
    (finding,) = core.issue_findings(initial)
    acknowledged = core.acknowledge_issue(initial, ISSUE.node_id, finding.revision)
    assert initial[ISSUE.node_id].reviewed_revision is None
    reordered = replace(ISSUE, labels=("bug", "docs"), assignees=("a", "b"))
    replay = core.reconcile_issues(acknowledged, (reordered,), observed_at="second")
    assert replay[ISSUE.node_id].last_seen_at == "second"
    assert core.issue_findings(replay) == ()
    edited = replace(ISSUE, body="Details arrived")
    changed = core.reconcile_issues(replay, (edited,), observed_at="third")
    (replacement,) = core.issue_findings(changed)
    assert replacement.revision != finding.revision
    assert replacement.id_for("pilot") == finding.id_for("pilot")
    with pytest.raises(ValueError, match="current open"):
        core.acknowledge_issue(changed, ISSUE.node_id, finding.revision)
    reviewed = core.acknowledge_issue(changed, ISSUE.node_id, replacement.revision)
    assert core.issue_findings(reviewed) == ()


def test_issue_disappearance_requires_complete_poll_and_matching_closure() -> None:
    initial = core.reconcile_issues({}, (ISSUE,), observed_at="first")
    closure = core.IssueClosure(ISSUE.number, ISSUE.node_id)
    for snapshot, closed in (
        (None, (closure,)),
        ((), ()),
        ((), (replace(closure, number=2),)),
        ((), (replace(closure, node_id="another"),)),
    ):
        replay = core.reconcile_issues(
            initial, snapshot, closed=closed, observed_at="second"
        )
        assert replay == initial
    closed = core.reconcile_issues(initial, (), closed=(closure,), observed_at="second")
    assert not closed[ISSUE.node_id].open
    assert core.issue_findings(closed) == ()
    assert core.issue_findings(initial)
    assert (
        core.reconcile_issues(initial, (ISSUE,), closed=(closure,), observed_at="first")
        == initial
    )


def test_reopening_invalidates_ack_with_unchanged_timestamp() -> None:
    initial = core.reconcile_issues({}, (ISSUE,), observed_at="first")
    (finding,) = core.issue_findings(initial)
    reviewed = core.acknowledge_issue(initial, ISSUE.node_id, finding.revision)
    closed = core.reconcile_issues(
        reviewed,
        (),
        closed=(core.IssueClosure(ISSUE.number, ISSUE.node_id),),
        observed_at="second",
    )
    reopened = core.reconcile_issues(closed, (ISSUE,), observed_at="third")
    (new_finding,) = core.issue_findings(reopened)
    assert new_finding.id_for("pilot") == finding.id_for("pilot")
    assert new_finding.revision != finding.revision
    with pytest.raises(ValueError, match="current open"):
        core.acknowledge_issue(reopened, ISSUE.node_id, finding.revision)
    assert core.reconcile_issues(reopened, (ISSUE,), observed_at="third") == reopened


def test_upstream_baseline_and_branch_change() -> None:
    upstream = core.Upstream("binding/binding", "master")
    first = core.UpstreamSnapshot("a", core.Release("1", "v1", "tagged"))
    assert core.compare_upstream(upstream, None, first) == ()
    assert core.compare_upstream(upstream, first, None) is None
    second = replace(first, branch_sha="b")
    assert core.compare_upstream(upstream, first, second) == (
        core.Finding(
            "upstream-branch", "binding/binding:master", "b", actionable=False
        ),
    )
    assert core.compare_upstream(upstream, second, second) == ()


@pytest.mark.parametrize(
    "release",
    [
        core.Release("2", "v1", "peeled"),
        core.Release("1", "v2", "peeled"),
        core.Release("1", "v1", "retargeted"),
        None,
    ],
)
def test_upstream_release_compares_id_tag_and_peeled_commit(
    release: core.Release | None,
) -> None:
    upstream = core.Upstream("binding/binding", "master")
    first = core.UpstreamSnapshot("same", core.Release("1", "v1", "peeled"))
    assert core.compare_upstream(upstream, first, first) == ()
    findings = core.compare_upstream(upstream, first, replace(first, release=release))
    assert findings is not None
    (finding,) = findings
    assert finding.kind == "upstream-release"
    assert finding.actionable == (release is not None)


def test_dependency_updates_use_ecosystem_order_and_filter_unusable_releases() -> None:
    def compare(ecosystem: core.Ecosystem, left: str, right: str) -> int:
        assert ecosystem == "PyPI"
        ranks = ("1.9", "1.10", "1!1.0")
        return ranks.index(left) - ranks.index(right)

    package = core.Package("PyPI", "maturin")
    releases = (
        core.RegistryVersion("1.10"),
        core.RegistryVersion("9", yanked=True),
        core.RegistryVersion("10rc1", stable=False),
        core.RegistryVersion("1!1.0"),
    )
    assert core.dependency_update(
        package, ("1!1.0", "1.9"), releases, compare
    ) == core.Finding("dependency-update", "PyPI:maturin", "1!1.0", actionable=False)
    assert core.dependency_update(package, ("1!1.0",), releases, compare) is None


def test_advisories_on_unchanged_locks_and_incomplete_osv() -> None:
    package = core.Package("crates.io", "binding")
    first = core.LockedVersion(package, "1.0.0")
    second = core.LockedVersion(package, "2.0.0")
    locks = (first, second, first)
    assert core.advisory_findings(locks, None) is None
    assert core.advisory_findings(locks, {first: ()}) is None
    assert core.advisory_findings(locks, {first: (), second: ()}) == ()
    advisory = core.Advisory("RUSTSEC-2026-0001", "first")
    result = {
        first: (advisory,),
        second: (advisory, core.Advisory("withdrawn", "first", withdrawn=True)),
    }
    findings = core.advisory_findings(locks, result)
    assert findings is not None
    (finding,) = findings
    assert finding.kind == "advisory"
    assert finding.actionable
    assert core.advisory_findings(reversed(locks), result) == findings
    changed = core.advisory_findings(locks, result | {second: ()})
    assert changed is not None
    (replacement,) = changed
    assert replacement.revision != finding.revision
    assert replacement.id_for("pilot") == finding.id_for("pilot")
    (gap,) = core.coverage_gaps(("git dependency",) * 2)
    assert gap.kind == "coverage-gap"


@pytest.mark.parametrize(
    ("runs", "age", "status"),
    [(None, 30, "unavailable"), ((), 29, "pending"), ((), 30, "missing")],
)
def test_ci_unavailable_and_grace(
    runs: core.Snapshot[core.WorkflowRun],
    age: float,
    status: core.CIStatus,
) -> None:
    result = core.classify_ci(
        "ci.yml", "current", runs, age_seconds=age, grace_seconds=30
    )
    assert result.status == status
    assert (result.finding is not None) == (status == "missing")


def test_ci_uses_latest_current_sha_push_and_current_attempt() -> None:
    old = core.WorkflowRun(
        head_sha="older",
        event="push",
        number=2,
        attempt=1,
        status="completed",
        conclusion="success",
    )
    pr = replace(old, head_sha="current", number=8, event="pull_request")
    first = replace(old, head_sha="current", number=3)
    red = replace(first, attempt=2, conclusion="failure")
    earlier = replace(first, number=1, attempt=4)
    result = core.classify_ci(
        "ci.yml",
        "current",
        (red, old, pr, first, earlier),
        age_seconds=60,
        grace_seconds=30,
    )
    assert result.status == "fail"
    assert result.finding is not None
    assert result.finding.actionable
    assert result.finding.kind == "ci-failure"
    for runs, status in (
        ((old, pr), "missing"),
        (
            (
                first,
                red,
                replace(red, attempt=3, status="in_progress", conclusion=None),
            ),
            "pending",
        ),
        ((red, replace(red, number=4, attempt=1, conclusion="success")), "pass"),
        ((replace(red, conclusion=None),), "unavailable"),
    ):
        assert (
            core.classify_ci(
                "ci.yml", "current", runs, age_seconds=60, grace_seconds=30
            ).status
            == status
        )


def test_finding_ids_are_stable_and_separate_repos_kinds_and_subjects() -> None:
    one = core.finding_id("a", "issue", "I_1")
    assert one == core.finding_id("a", "issue", "I_1")
    ids = {
        one,
        core.finding_id("b", "issue", "I_1"),
        core.finding_id("a", "advisory", "I_1"),
        core.finding_id("a", "issue", "I_2"),
    }
    assert len(ids) == 4
