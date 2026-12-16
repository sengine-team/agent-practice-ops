"""Read-only GitHub queries for one maintenance run."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from urllib.parse import quote, urlparse

from .core import Issue, Release, UpstreamSnapshot, WorkflowRun
from .github_parse import issue_from_payload, next_link, workflow_run
from .http import SourceError
from .jsonutil import JsonMap, as_list, as_map, int_field, read_value, text_field

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .http import HttpClient

_API = "https://api.github.com"
_PAGE_LIMIT = 20


@dataclass(frozen=True)
class BranchTip:
    sha: str
    committed_at: datetime


@dataclass(frozen=True)
class IssueLookup:
    number: int
    node_id: str
    open: bool


def _headers(token: str | None) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "agent-ops-maintenance",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


class GitHub:
    """Read issues, commits, releases, lockfiles, and workflow runs."""

    def __init__(self, http: HttpClient, token: str | None) -> None:
        self._http: HttpClient = http
        self._headers: dict[str, str] = _headers(token)

    def branch_tip(self, repo: str, branch: str) -> BranchTip:
        """Resolve one branch to its commit SHA and committer time."""
        try:
            payload = self._object(
                f"{_API}/repos/{repo}/branches/{quote(branch, safe='')}"
            )
            commit = as_map(payload.get("commit"), "commit")
            nested = as_map(commit.get("commit"), "commit")
            committer = as_map(nested.get("committer"), "committer")
            when = datetime.fromisoformat(
                text_field(committer, "date").replace("Z", "+00:00")
            )
            if when.tzinfo is None:
                raise ValueError("naive commit date")
            return BranchTip(text_field(commit, "sha"), when)
        except ValueError as exc:
            raise SourceError("commit date") from exc

    def open_issues(self, repo: str) -> tuple[Issue, ...]:
        """Poll every open issue page. Pull requests stay marked and are not reviewed."""
        try:
            rows = self._pages(f"{_API}/repos/{repo}/issues?state=open&per_page=100")
            return tuple(issue_from_payload(item) for item in rows)
        except ValueError as exc:
            raise SourceError("issue shape") from exc

    def lookup_issue(self, repo: str, number: int) -> IssueLookup | None:
        """Return one issue, or None when GitHub answers 404."""
        url = f"{_API}/repos/{repo}/issues/{number}"
        response = self._http.request("GET", url, headers=self._headers)
        if response.status == 404:
            return None
        if response.status != 200:
            raise SourceError(f"issue status {response.status}")
        try:
            payload = as_map(read_value(response.body.decode("utf-8")), "issue")
        except ValueError as exc:
            raise SourceError("issue JSON") from exc
        return IssueLookup(
            int_field(payload, "number"),
            text_field(payload, "node_id"),
            text_field(payload, "state") == "open",
        )

    def upstream(self, repo: str, branch: str) -> UpstreamSnapshot:
        """Read the upstream branch SHA and the latest stable release, if any."""
        tip = self.branch_tip(repo, branch)
        return UpstreamSnapshot(tip.sha, self._release(repo))

    def file_text(self, repo: str, path: str, sha: str) -> str:
        """Read one file at an immutable commit."""
        url = f"{_API}/repos/{repo}/contents/{quote(path, safe='/')}?ref={quote(sha, safe='')}"
        headers = dict(self._headers)
        headers["Accept"] = "application/vnd.github.raw"
        response = self._http.request("GET", url, headers=headers)
        if response.status != 200:
            raise SourceError(f"file status {response.status}")
        try:
            return response.body.decode("utf-8")
        except UnicodeError as exc:
            raise SourceError("file encoding") from exc

    def workflow_runs(
        self, repo: str, workflow: str, sha: str
    ) -> tuple[WorkflowRun, ...]:
        """Read push runs for one workflow. The caller keeps the exact SHA."""
        quoted = quote(workflow, safe="")
        url = (
            f"{_API}/repos/{repo}/actions/workflows/{quoted}/runs"
            f"?head_sha={quote(sha, safe='')}&event=push&per_page=100"
        )
        try:
            payload = self._object(url)
            rows = as_list(payload.get("workflow_runs"), "workflow_runs")
            return tuple(workflow_run(item) for item in rows)
        except ValueError as exc:
            raise SourceError("workflow shape") from exc

    def _release(self, repo: str) -> Release | None:
        try:
            rows = self._pages(f"{_API}/repos/{repo}/releases?per_page=30")
            for item in rows:
                row = as_map(item, "release")
                if row.get("draft") is True or row.get("prerelease") is True:
                    continue
                tag = text_field(row, "tag_name")
                return Release(str(int_field(row, "id")), tag, self._peel(repo, tag))
        except ValueError as exc:
            raise SourceError("release shape") from exc
        return None

    def _peel(self, repo: str, tag: str) -> str:
        ref = self._object(f"{_API}/repos/{repo}/git/ref/tags/{quote(tag, safe='')}")
        obj = as_map(ref.get("object"), "object")
        sha = text_field(obj, "sha")
        if text_field(obj, "type") == "commit":
            return sha
        tag_obj = self._object(f"{_API}/repos/{repo}/git/tags/{quote(sha, safe='')}")
        target = as_map(tag_obj.get("object"), "object")
        return text_field(target, "sha")

    def _object(self, url: str) -> JsonMap:
        try:
            return as_map(self._json(url), "object")
        except ValueError as exc:
            raise SourceError("github JSON") from exc

    def _fetch(self, url: str) -> tuple[object, Mapping[str, str]]:
        response = self._http.request("GET", url, headers=self._headers)
        if response.status != 200:
            raise SourceError(f"github status {response.status}")
        try:
            return read_value(response.body.decode("utf-8")), response.headers
        except ValueError as exc:
            raise SourceError("github JSON") from exc

    def _json(self, url: str) -> object:
        body, _headers = self._fetch(url)
        return body

    def _pages(self, url: str) -> list[object]:
        items: list[object] = []
        current = url
        for _page in range(_PAGE_LIMIT):
            body, headers = self._fetch(current)
            try:
                items.extend(as_list(body, "page"))
            except ValueError as exc:
                raise SourceError("github page") from exc
            nxt = next_link(headers.get("link", ""))
            if nxt is None:
                return items
            if not _github_url(nxt):
                raise SourceError("github page host")
            current = nxt
        raise SourceError("github page limit")


def _github_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" and parsed.netloc == "api.github.com"


def github_headers(token: str | None) -> Mapping[str, str]:
    """Expose header construction for tests that inspect credentials stay off URLs."""
    return _headers(token)
