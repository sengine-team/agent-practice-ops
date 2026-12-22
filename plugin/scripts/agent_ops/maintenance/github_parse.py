"""Turn GitHub JSON rows into maintenance observations."""

from __future__ import annotations

from .core import Issue, WorkflowRun
from .http import SourceError
from .jsonutil import as_list, as_map, int_field, text_field


def next_link(header: str) -> str | None:
    """Return the URL in a GitHub ``Link`` header whose rel is ``next``."""
    for part in header.split(","):
        if 'rel="next"' not in part:
            continue
        start, end = part.find("<"), part.find(">")
        if start >= 0 and end > start:
            return part[start + 1 : end]
    return None


def issue_from_payload(value: object) -> Issue:
    """Read one issue object. A pull request entry stays marked as one."""
    row = as_map(value, "issue")
    body = row.get("body")
    if body is not None and not isinstance(body, str):
        raise SourceError("issue body")
    return Issue(
        node_id=text_field(row, "node_id"),
        number=int_field(row, "number"),
        updated_at=text_field(row, "updated_at"),
        title=text_field(row, "title"),
        body=body,
        labels=_names(row.get("labels", []), "labels"),
        assignees=_names(row.get("assignees", []), "assignees"),
        milestone=_milestone(row.get("milestone")),
        pull_request="pull_request" in row,
    )


def workflow_run(value: object) -> WorkflowRun:
    """Read one Actions run object."""
    row = as_map(value, "workflow_run")
    conclusion = row.get("conclusion")
    if conclusion is not None and not isinstance(conclusion, str):
        raise SourceError("workflow conclusion")
    return WorkflowRun(
        head_sha=text_field(row, "head_sha"),
        event=text_field(row, "event"),
        number=int_field(row, "run_number"),
        attempt=int_field(row, "run_attempt"),
        status=text_field(row, "status"),
        conclusion=conclusion,
    )


def _names(value: object, field: str) -> tuple[str, ...]:
    rows = as_list(value, field)
    found: list[str] = []
    key = "name" if field == "labels" else "login"
    for item in rows:
        row = as_map(item, field)
        name = row.get(key)
        if not isinstance(name, str):
            raise SourceError(f"{field} name")
        found.append(name)
    return tuple(found)


def _milestone(value: object) -> str | None:
    if value is None:
        return None
    row = as_map(value, "milestone")
    title = row.get("title")
    if not isinstance(title, str):
        raise SourceError("milestone title")
    return title
