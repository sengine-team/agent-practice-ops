"""Command-line entry point for worker dispatch."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import dispatch_gate, dispatch_worker, divisions, herdr_launch
from agent_ops.jsontypes import is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.jsontypes import JsonObject


def configure_dispatch_parser(
    cmd: argparse.ArgumentParser, kinds: tuple[str, ...]
) -> None:
    """Register ``agent-ops dispatch`` flags on ``cmd``."""
    _ = cmd.add_argument("repo", help="target repository path or project name")
    _ = cmd.add_argument("task", help="concise task brief for the worker")
    _ = cmd.add_argument(
        "--mode", choices=dispatch_worker.DISPATCH_MODES, default="build", help="mode"
    )
    _ = cmd.add_argument(
        "--kind", choices=kinds, default=None, help="host kind (auto if omitted)"
    )
    _ = cmd.add_argument("--model", help="native model ID for the selected host")
    _ = cmd.add_argument(
        "--strength",
        choices=("light", "balanced", "max", "frontier", "fast"),
        help="model tier for quota selection or an agy build/garden worker (fast aliases light)",
    )
    _ = cmd.add_argument(
        "--effort",
        choices=("low", "medium", "high", "xhigh"),
        help="reasoning effort (high selects Neon High for agy build/garden workers)",
    )
    _ = cmd.add_argument(
        "--codex-config",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="repeatable Codex -c override for this launch only (codex workers)",
    )
    cmd.epilog = dispatch_worker.MODEL_HELP
    _ = cmd.add_argument(
        "--name", default="", help="optional descriptive worker and tab name"
    )
    _ = cmd.add_argument("--permissions", choices=herdr_launch.PERMISSION_LEVELS)
    _ = cmd.add_argument("--interactive", action="store_true", help="int:<slug> tab")
    _ = cmd.add_argument(
        "--oversee-scope",
        choices=dispatch_worker.OVERSEE_SCOPES,
        default="",
        help="General Staff (oversee) scope for non-interactive investigate/review on division repos",
    )
    _ = cmd.add_argument(
        "--receipt", action="store_true", help="print a tagged dispatch receipt"
    )
    _ = cmd.add_argument(
        "--hook-change", action="store_true", help="may stage reviewed hook files"
    )
    dispatch_worker.add_offload_flags(cmd)
    dispatch_gate.add_flags(cmd)


def cmd_dispatch_args(
    args: argparse.Namespace,
    perm_fn: Callable[[str, int, str | None], herdr_launch.PermSpec],
    link_fn: Callable[[str, str], tuple[str, ...]] | None = None,
) -> int:
    """Parse and dispatch one worker request."""
    opts = dispatch_worker.options_from_args(args, perm_fn)
    return cmd_dispatch(opts, link_fn, receipt=args.receipt)


def _write_batch_result(res: dispatch_worker.DispatchResult) -> None:
    if os.environ.get("AGENT_OPS_BATCH_RESULT") != "1":
        return
    status = "launched"
    if res.undelivered:
        status = "undelivered"
    elif res.error:
        status = "refused"
    elif res.dry_run:
        status = "dry-run"
    elif res.queued:
        status = "queued"
    elif res.waiting_on_prompt:
        status = "waiting-on-prompt"
    _ = sys.stdout.write(
        json.dumps(
            {
                "status": status,
                "queue_id": res.queued,
                "dispatch_id": res.dispatch_id,
            }
        )
        + "\n"
    )


def _write_dispatch_result(
    opts: dispatch_worker.DispatchOptions,
    res: dispatch_worker.DispatchResult,
    link_fn: Callable[[str, str], tuple[str, ...]] | None,
    *,
    receipt: bool = False,
) -> int:
    if res.policy_note:
        _ = sys.stdout.write(f"{res.policy_note}\n")
    if res.error:
        _ = sys.stderr.write(f"agent-ops: {res.error}\n")
        return 1
    if receipt:
        _ = sys.stdout.write(res.receipt())
    if res.dry_run or res.queued:
        return 0
    if link_fn is not None and (linked := link_fn(opts.task, res.dispatch_id)):
        _ = sys.stdout.write(
            f"linked {res.dispatch_id} to handoff {', '.join(linked)}\n"
        )
    trust = " (approved folder trust)" if res.trust_approved else ""
    host = f"{res.kind}, {res.model}" if res.model else res.kind
    _ = sys.stdout.write(
        f"dispatched {res.agent} ({host}, {res.mode}) in "
        f"{res.workspace} / {res.pane} for {res.repo.name} "
        f"[division: {res.division}]{trust}{res.fallback and '. ' + res.fallback}\n"
    )
    if res.waiting_on_prompt:
        _ = sys.stdout.write(
            f"Pane {res.pane} ({res.agent}) is waiting on a startup prompt{dispatch_worker.waiting_suffix(res.policy_note)}.\n"
        )
    return 0


def cmd_dispatch(
    opts: dispatch_worker.DispatchOptions,
    link_fn: Callable[[str, str], tuple[str, ...]] | None = None,
    *,
    receipt: bool = False,
) -> int:
    """CLI entry point for ``agent-ops dispatch``."""
    denied = divisions.require_orchestrator(os.environ)
    if denied is not None:
        _ = sys.stderr.write(f"agent-ops: {denied}\n")
        return 1
    if opts.mode == "investigate" and dispatch_worker.FILE_OUTPUT.search(opts.task):
        _ = sys.stderr.write(
            "agent-ops: warning: Investigate mode is read-only. Findings go in the division brief. Use build mode if you need a report saved to disk.\n"
        )
    try:
        res = dispatch_gate.dispatch(opts)
    except (OSError, TypeError, ValueError) as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    _write_batch_result(res)
    return _write_dispatch_result(opts, res, link_fn, receipt=receipt)


def _dispatch_one(row: object) -> tuple[int, str, str]:
    if not is_list(row) or len(row) < 2:
        return 2, "", "expected [repo, task, ...flags]"
    args = [arg for arg in row if isinstance(arg, str)]
    if len(args) != len(row):
        return 2, "", "dispatch arguments must be strings"
    launcher = Path(__file__).resolve().parents[1] / "agent-ops"
    try:
        result = subprocess.run(
            [sys.executable, str(launcher), "dispatch", *args],
            stdin=subprocess.DEVNULL,
            env={**os.environ, "AGENT_OPS_BATCH_RESULT": "1"},
            capture_output=True,
            text=True,
            check=False,
            errors="replace",
        )
    except (OSError, ValueError) as exc:
        return 2, "", str(exc)
    return result.returncode, result.stdout, result.stderr


def _batch_result(
    index: int, preflight: JsonObject, outcome: tuple[int, str, str]
) -> dict[str, object]:
    code, out, err = outcome
    header, _, body = out.partition("\n")
    result = loads_object(header)
    if result is not None and "status" in result:
        out = body
    else:
        result = {"status": "failed" if code else "unknown"}
    return {
        **result,
        "index": index,
        "preflight": preflight,
        "exit_code": code,
        "stdout": out,
        "stderr": err,
    }


def cmd_batch(*, preview: bool = False) -> int:
    """Each child runs the ordinary dispatch CLI with its own admission checks."""
    try:
        rows: object = json.load(sys.stdin)
    except ValueError as exc:
        _ = sys.stderr.write(f"invalid dispatch batch: {exc}\n")
        return 2
    if not is_list(rows) or not rows:
        _ = sys.stderr.write(
            "expected a nonempty JSON array of dispatch argument arrays\n"
        )
        return 2
    from agent_ops import dispatch_preview
    from agent_ops.spawn import KINDS

    parser = argparse.ArgumentParser(
        prog="dispatch", add_help=False, exit_on_error=False
    )
    configure_dispatch_parser(parser, KINDS)
    reports = dispatch_preview.preview(rows, parser)
    if preview:
        for index, report in enumerate(reports):
            print(json.dumps({"index": index, **report}))
        return int(any(r["scope"] == "invalid" for r in reports))
    for index, report in enumerate(reports):
        if report["scope"] in ("overlap", "unknown"):
            print(
                f"batch[{index}] scope advisory: {json.dumps(report)}",
                file=sys.stderr,
                flush=True,
            )
    failed = False
    with ThreadPoolExecutor(max_workers=8) as pool:
        pending = {pool.submit(_dispatch_one, row): i for i, row in enumerate(rows)}
        for future in as_completed(pending):
            code, out, err = future.result()
            failed |= code != 0
            record = _batch_result(
                pending[future], reports[pending[future]], (code, out, err)
            )
            _ = sys.stdout.write(json.dumps(record) + "\n")
            sys.stdout.flush()
    return int(failed)
