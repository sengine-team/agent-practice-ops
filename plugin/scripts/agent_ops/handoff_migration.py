"""Move explicitly reconciled Oversee handoffs through a restartable journal."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions, inbox_cutover
from agent_ops.handoff_journal import (
    MigrationError as MigrationError,
)
from agent_ops.handoff_journal import (
    journal_ids,
    marked,
    partition,
    read_queue,
    sync_directory,
    write_queue,
)
from agent_ops.handoff_records import decode_handoff, unique_entry
from agent_ops.inbox_cutover import mode as mode

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from agent_ops.handoff_records import Handoff
    from agent_ops.jsontypes import JsonObject


class Migration:
    """Access the two Oversee queues under their shared queue lock."""

    def __init__(self, folder: Path) -> None:
        self.folder: Path = folder
        self.legacy: Path = folder / "oversee.json"
        self.inbox: Path = folder / "inbox" / "oversee.json"
        self.journal: Path = folder / inbox_cutover.JOURNAL

    def entries(self) -> Iterator[tuple[Path, Handoff]]:
        moving = self.pending()
        paths = {*self.folder.glob("*.json"), *(self.folder / "inbox").glob("*.json")}
        if moving:
            paths.add(self.inbox)
        for path in sorted(paths):
            if path.parent.name == "inbox" and path.name.endswith(".delivery.json"):
                continue
            for raw in self._view(path, moving):
                if (item := decode_handoff(raw)) is not None:
                    yield path, item

    def pending(self) -> list[JsonObject]:
        if not self.journal.exists():
            return []
        rows = read_queue(self.journal)
        if not rows:
            raise MigrationError(f"Empty migration journal {self.journal}.")
        return rows

    def require_committed(self, handoff_id: str) -> None:
        if handoff_id in journal_ids(self.pending()):
            msg = "Oversee handoff is being migrated. Run handoff migrate-oversee --resume in hold mode."
            raise MigrationError(msg)

    def _view(self, path: Path, moving: list[JsonObject]) -> list[JsonObject]:
        rows = divisions.read_json_list(path)
        if not moving or path not in (self.legacy, self.inbox):
            return rows
        keep, _ = partition(rows, journal_ids(moving))
        return [*keep, *map(marked, moving)] if path == self.inbox else keep

    def finish(self, moving: list[JsonObject]) -> None:
        ids = journal_ids(moving)
        old, source = partition(read_queue(self.legacy), ids)
        new, destination = partition(read_queue(self.inbox), ids)
        if (source and source != moving) or (
            destination and (source or destination != list(map(marked, moving)))
        ):
            msg = "Oversee records changed during migration. Preserve the journal and reconcile."
            raise MigrationError(msg)
        write_queue(self.legacy, old)
        write_queue(self.inbox, [*new, *map(marked, moving)])
        self.journal.unlink()
        sync_directory(self.folder)

    def stage(self, ids: set[str]) -> list[JsonObject]:
        _, moving = partition(read_queue(self.legacy), ids)
        if journal_ids(moving) != ids:
            raise MigrationError("Selected IDs differ from the pending legacy rows.")
        for row in moving:
            item = decode_handoff(row)
            if (
                item is None
                or item.division != inbox_cutover.OVERSEE
                or item.inbox
                or row.get("delivered") is not None
                or row.get("done") is not None
            ):
                msg = f"Cannot move {row.get('id')}: expected a pending Oversee legacy row."
                raise MigrationError(msg)
        if moving:
            write_queue(self.journal, moving)
        return moving

    def run(self, ids: list[str], obsolete: set[str]) -> int:
        if mode() != "hold":
            msg = "Set the Oversee inbox cutover to hold before migrating."
            raise MigrationError(msg)
        moving = self.pending()
        if moving and ids:
            msg = "Run handoff migrate-oversee --resume before requesting another move."
            raise MigrationError(msg)
        if ids:
            moving = self.stage(self._selected(ids, obsolete, list(self.entries())))
        if moving:
            self.finish(moving)
        return len(moving)

    def _selected(
        self,
        ids: list[str],
        obsolete: set[str],
        entries: list[tuple[Path, Handoff]],
    ) -> set[str]:
        pending: set[str] = set()
        for handoff_id in ids:
            found = unique_entry(entries, handoff_id)
            if found is None or found[1].division != inbox_cutover.OVERSEE:
                msg = f"No unique Oversee handoff {handoff_id}."
                raise MigrationError(msg)
            if found[0] == self.inbox:
                continue
            if found[0] != self.legacy or handoff_id in obsolete:
                msg = f"Cannot migrate {handoff_id}: wrong queue or obsolete decision receipt."
                raise MigrationError(msg)
            pending.add(handoff_id)
        return pending


def migrate_oversee(folder: Path, ids: list[str], obsolete: set[str]) -> int:
    """Move exact IDs, or resume a staged move with an empty ID list."""
    migration = Migration(folder)
    with (
        divisions.file_lock(folder / "queues"),
        divisions.file_lock(migration.legacy),
        divisions.file_lock(migration.inbox),
        divisions.file_lock(migration.journal),
    ):
        return migration.run(ids, obsolete)
