"""An approval covers one exact set of inputs and needs cleared holds."""

from __future__ import annotations

import time
from contextlib import nullcontext
from typing import TYPE_CHECKING

import pytest
from agent_ops import release_lifecycle, release_receipts
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path


def test_refuse_changed_evidence_and_open_hold_on_retry(tmp_path: Path) -> None:
    scope = JsonObject(
        commit="sha",
        digest="bundle",
        contract="contract",
        candidate_receipt="receipt",
        installer="installer",
        recovery="manifest",
        delivers=["none"],
    )
    inventory, rehearsals = JsonObject(), JsonObject()
    for host, profile in release_receipts.profiles().items():
        inventory[host] = "initial"
        rehearsals[host] = JsonObject(
            scope,
            before="initial",
            host=host,
            profile=profile,
            result="pass",
            timestamp=time.time(),
            event=host,
        )
    scope.update(inventory=inventory, rehearsals=rehearsals)
    decision = JsonObject(
        approved=release_lifecycle.consent_key(scope),
        owner_record="yes",
        holds_cleared=True,
    )
    activated: list[str] = []

    def fail() -> None:
        activated.append("partial")
        raise OSError("activation failed")

    def run(evidence: JsonObject) -> str:
        return release_lifecycle.transaction(
            tmp_path,
            "workstation",
            "install",
            evidence,
            release_lifecycle.Operations(
                nullcontext(),
                lambda: decision,
                lambda: "initial",
                fail,
                JsonObject,
                lambda: None,
            ),
        )

    assert run(scope) == "rolled-back"
    with pytest.raises(ValueError, match="authorization"):
        _ = run(JsonObject(scope, commit="other"))
    decision["holds_cleared"] = False
    with pytest.raises(ValueError, match="clearance"):
        _ = run(scope)
    assert activated == ["partial"]
