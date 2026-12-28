"""Verification batch store."""

from __future__ import annotations

import fcntl
import socket
import time
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import ledger
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from contextlib import AbstractContextManager

    from agent_ops.commands import Runner


PROFILE = "ci"


@dataclass(frozen=True)
class Member:
    dispatch: str
    previous: str
    candidate: str
    merge: str = ""


@dataclass(frozen=True)
class Batch:
    repo: Path
    folder: Path
    target: str
    git: Runner
    checking: Callable[[], AbstractContextManager[None]] = field(
        default=nullcontext, compare=False, repr=False
    )

    @contextmanager
    def lease(self) -> Generator[None]:
        """Serialize integration across linked checkouts without blocking launches."""
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.folder / "integration.lock").open("a") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    @property
    def ref(self) -> str:
        return f"refs/heads/{self.target}"

    def run(self, *args: str) -> tuple[int, str]:
        result = self.git(["-C", str(self.repo), *args])
        return result.returncode, result.stdout.strip()

    def tip(self) -> str:
        code, sha = self.run("rev-parse", "--verify", self.ref)
        if code:
            raise ValueError(f"cannot read batch target {self.ref}")
        return sha

    def record(self, kind: str, **fields: object) -> None:
        ledger.append(self.folder, kind, time.time(), **fields)

    def record_storage(self, kind: str, commit: str, **fields: object) -> None:
        ledger.append_durable(
            self.folder, kind, time.time(), commit=commit, profile=PROFILE, **fields
        )

    def entries(self) -> list[ledger.Entry]:
        return ledger.read(self.folder)

    def active_events(self) -> list[ledger.Entry]:
        events = self.entries()
        for index in range(len(events) - 1, -1, -1):
            if events[index].kind in ("published", "reverted", "stale-cleared"):
                return events[index + 1 :]
        return events

    def pending(self) -> list[Member]:
        """Read members of the batch that has not been published or reverted."""
        rows: dict[str, Member] = {}
        for event in self.active_events():
            if event.kind not in ("planned", "merged-unverified", "cancelled"):
                continue
            dispatch = _field(event, "dispatch")
            if event.kind == "cancelled":
                rows.pop(dispatch, None)
            else:
                rows[dispatch] = Member(
                    dispatch,
                    _field(event, "previous"),
                    _field(event, "candidate"),
                    _field(event, "merge") if event.kind == "merged-unverified" else "",
                )
        return list(rows.values())

    def retired(self, dispatch: str, candidate: str) -> bool:
        return any(
            row.kind == "reverted"
            and (
                candidate in _strings(row, "candidates")
                or dispatch in _strings(row, "dispatches")
            )
            for row in self.entries()
        )

    def recovered(self, base: str) -> bool:
        return any(
            row.kind == "reverted" and row.fields.get("commit") == base
            for row in self.entries()
        )

    def recovery_dispatch(self) -> str:
        return next(
            (
                _field(row, "dispatch")
                for row in reversed(self.active_events())
                if row.kind == "recovery-bound"
            ),
            "",
        )

    def record_member(self, kind: str, member: Member) -> None:
        self.record(
            kind,
            dispatch=member.dispatch,
            previous=member.previous,
            candidate=member.candidate,
            merge=member.merge,
        )

    def recover(self) -> list[Member]:
        """Resolve a planned member by checking the exact merge parents."""
        rows = self.pending()
        if not rows or rows[-1].merge:
            return rows
        member = rows.pop()
        tip = self.tip()
        if tip == member.previous:
            if (
                self.run("rev-parse", "--verify", "-q", "MERGE_HEAD")[0] == 0
                and self.run("merge", "--abort")[0] != 0
            ):
                raise ValueError("cannot abort the interrupted batch merge")
            self.record_member("cancelled", member)
            return rows
        if self.run("rev-list", "--parents", "-n", "1", tip) == (
            0,
            f"{tip} {member.previous} {member.candidate}",
        ):
            recovered = Member(member.dispatch, member.previous, member.candidate, tip)
            self.record_member("merged-unverified", recovered)
            return [*rows, recovered]
        raise ValueError("batch target moved during an interrupted merge")

    def result(self, commit: str) -> FullResult | None:
        for row in reversed(self.entries()):
            if (
                row.kind not in ("full-started", "full-result")
                or row.fields.get("commit") != commit
            ):
                continue
            if (row.fields.get("profile"), row.fields.get("host")) != (
                PROFILE,
                socket.gethostname(),
            ):
                continue
            passed = row.fields.get("passed")
            code = row.fields.get("exit_code")
            if (
                row.kind == "full-started"
                or type(passed) is not bool
                or type(code) is not int
                or passed != (code == 0)
            ):
                return None
            storage = row.fields.get("storage_exhausted")
            return FullResult(
                passed,
                Path(_field(row, "log")),
                storage if isinstance(storage, bool) else None,
            )
        return None

    def verify_pending(self, commit: str, result: FullResult | None) -> FullResult:
        """Verify under the integration lease, including a bounded storage retry."""
        from agent_ops.verification_merge_checks import verify_pending

        return verify_pending(self, commit, result)


@dataclass(frozen=True)
class FullResult:
    passed: bool
    log: Path
    storage_exhausted: bool | None = None


def _field(row: ledger.Entry, key: str) -> str:
    value = row.fields.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"invalid batch ledger field {key}")
    return value


def _strings(row: ledger.Entry, field: str) -> list[object]:
    raw = row.fields.get(field)
    if not is_list(raw):
        raise ValueError(f"invalid batch ledger {field}")
    return raw
