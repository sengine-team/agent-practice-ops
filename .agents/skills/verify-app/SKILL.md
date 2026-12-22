---
name: verify-app
description: Verify Agent Ops operator flows from a checkout using disposable CLI state, real Git repositories and simulated host launches.
---

# Verify Agent Ops

## Launch

Run these commands in Bash from the repository root. The CLI runs directly from the checkout.
Keep the same shell for Drive and Cleanup.

```bash
set -eo pipefail
export TMPDIR=/var/tmp
proof=$(mktemp -d "$TMPDIR/agent-ops-proof.XXXXXXXX")
scratch=$(mktemp -d "$TMPDIR/agent-ops-drive.XXXXXXXX")
mkdir "$scratch/repo"
git -C "$scratch/repo" init -q
ops=$(pwd)/plugin/scripts/agent-ops
drive() {
    (cd "$scratch/repo" && env -i PATH="$PATH" HOME="$scratch" \
        XDG_CONFIG_HOME="$scratch/config" XDG_STATE_HOME="$scratch/state" \
        AGENT_RUNS_NO_TICK=1 "$ops" "$@")
}
drive --help > "$proof/help.txt"
```

## Doctor

Check for Bash, Git, jq, Python 3, uv and just. Run the following from the checkout.
If the docs scaffold rejects the feature kind, select a feature-capable Agent Practice Docs installation for scaffolding.

```bash
for tool in bash git jq python3 uv just; do command -v "$tool" || exit 1; done
agent-practice-docs new feature probe --status draft --dry-run
just --list
```

## Drive

Use the inputs and expected results beside each ID in the [feature index](../../../docs/features/README.md).
For `feat.declare-worker-run`, save a real command transcript and query the returned run ID.

```bash
drive start 30m "Check fixture" | tee "$proof/start.txt"
run=$(grep -Eo 'r-[0-9]{8}-[0-9]{4}-[0-9a-f]{4}' "$proof/start.txt" | head -1)
drive status "$run" --json | tee "$proof/status.json"
jq -e --arg run "$run" '.id == $run and .status == "running" and .title == "Check fixture"' "$proof/status.json"
```

Use `just test plugin/tests/maintenance` to verify maintenance config, stored findings and acknowledgment against simulated API responses. The installer smoke covers `--maintenance-timer`.

Use the matching replay for subdirectory dispatch, offload list, scheduling, estimates, workspace cleanup, warm-clone sync, dispatch gates, plugin scoping, agent-ops message routing, plan validation, protected verification inputs, Codex selection, Grok startup/delivery, standing-desk isolation, token/cache-efficiency telemetry, and unified installer checks.
The dispatch tests use real Git and capture Herdr requests. They simulate host and quota responses.
Strength and effort flags are forwarded to quota-select when `--kind` is omitted. An older quota-select that rejects the flags is retried without them. An explicit `--kind` or `--model` stays in place.
For dispatch, `--strength light` and the legacy alias `--strength fast` both request the same lower-cost model tier.
The smoke test runs `./install.sh` (backed by `scripts/install.bash`) with disposable host commands.

```bash
if command -v wait-for-cpu >/dev/null; then wait-for-cpu; fi
just test -v \
  plugin/tests/test_dispatch_worktree.py::test_civ_build_routes_by_subdirectory_and_isolates_containing_repo \
  plugin/tests/test_units.py::test_invalid_start_plan_leaves_no_run \
  plugin/tests/test_scope_gate.py::test_protected_write_requires_exact_approval \
  plugin/tests/test_scope_gate.py::test_integrator_restores_a_hidden_protected_configuration_change \
  plugin/tests/test_dispatch_worker.py::test_dispatch_rotates_codex_models \
  plugin/tests/test_dispatch.py::test_tick_keeps_kind_from_start \
  plugin/tests/test_dispatch_worker.py::test_explicit_provider_bypasses_worker_cutoff_until_expiry \
  plugin/tests/test_prompts.py::test_pick_retries_when_quota_select_rejects_strength \
  plugin/tests/test_prompts.py::test_pinned_kind_skips_quota_pick \
  plugin/tests/test_oversee_dispatch.py::test_dispatch_strength_keeps_kind_and_model_pins \
  plugin/tests/test_pipeline.py::test_pipeline_forwards_strength_and_keeps_kind_and_model_pins \
  plugin/tests/test_grok_startup.py::test_verified_start_approves_a_visible_directory_trust_prompt \
  plugin/tests/test_grok_prompt.py::test_grok_waits_for_composer_and_checks_submission \
  plugin/tests/test_standing_desk.py::test_cli_resolves_the_calling_run_on_a_standing_desk \
  plugin/tests/test_standing_desk.py::test_integrator_reset_keeps_the_agent_binding \
  plugin/tests/test_clean_receipt.py::test_clean_holds_offloaded_worker_on_its_host_until_manual_brief \
  plugin/tests/test_clean_receipt.py::test_clean_force_bypasses_receipt_and_dirty_holds_but_keeps_focused \
  plugin/tests/test_pipeline.py::test_pipeline_end_to_end_build_review_fast_forward_without_push \
  plugin/tests/test_pipeline.py::test_pipeline_attach_dispatch_and_explicit_push \
  plugin/tests/test_token_usage.py::test_usage_and_garden_cli_json_and_human_outputs_with_division_digests \
  plugin/tests/test_token_usage.py::test_dispatch_completion_attributes_totals_on_clean_merge \
  plugin/tests/test_prebrief_audit.py \
  plugin/tests/test_folder_trust.py \
  plugin/tests/test_plugin_scope.py \
  plugin/tests/test_offload.py \
  plugin/tests/test_offload_schedule.py \
  plugin/tests/test_offload_sync.py \
  plugin/tests/test_offload_default.py \
  plugin/tests/test_bounded_lists_and_garden_prune.py \
  plugin/tests/test_cleanup.py \
  plugin/tests/test_host_clean.py \
  plugin/tests/test_message.py \
  plugin/tests/test_message_receipts.py \
  2>&1 | tee "$proof/replays.txt"
just smoke 2>&1 | tee "$proof/installer.txt"
```

For decision routing, standing handoffs, leader rotation, Codex hook recovery and run reconciliation,
use the replay named in each page's Verification section. Choose a disposable fixture for
actions that would deliver a message, change a real installation or land work.

## Evidence

Keep the proof directory printed by Cleanup. Record the feature ID, command, exit status and
observed result. Record Pass when the expected state or assertion holds and Fail with the mismatch
when it does not. Record Unrun with the reason for any skipped drive. Live host launches and
external deliveries are Unrun (external side-effect) in the fixture replays.

## Cleanup

The installer removes its temporary installation on exit. Remove the CLI fixture and retain its transcripts.

```bash
rm -rf -- "${scratch:?}"
test -s "$proof/status.json"
printf 'Evidence in %s\n' "$proof"
```

## Helpers

`plugin/tests/conftest.py` isolates pytest state and blocks live host tools.
`tests/install-smoke.bash` prepares the temporary host commands for `just smoke`.

## Feature-to-Source Map

Feature paths are relative to `docs/features/`. Python module paths below are relative to
`plugin/scripts/agent_ops/`. Paths beginning with `./` are relative to the repository root.

| Feature | Implementation paths |
| --- | --- |
| decision-routing.md | `decisions_cli.py`, `decision_*.py`, `wake.py`, `wake_scan.py` |
| leader-rotation.md | `rotate*.py`, `rotation_stop.py`, `oversee*.py`, `./plugin/systemd/agent-oversee-rotate.*` |
| codex-hook-recovery.md | `codex_*.py`, `herdr_launch.py`, `./install.sh`, `./scripts/install.bash`, `./plugin/hooks/codex/*` |
| standing-handoffs.md | `handoff*.py`, `inbox_cutover.py`, `cli.py`, `wake.py` |
| worker-run-reconciliation.md | `run_completion.py`, `reconcile.py`, `landing_*.py`, `dispatch.py`, `summary*.py`, `fleet.py` |
| subdirectory-dispatch.md | `dispatch_cli.py`, `dispatch_worker.py`, `dispatch_worktree*.py`, `divisions_match.py`, `dispatch_context.py` |
| offload-dispatch.md | `offload.py`, `offload_cli.py`, `offload_parse.py`, `offload_probe.py`, `offload_select.py`, `offload_toggle.py`, `offload_policy.py`, `offload_estimate.py`, `offload_local.py`, `offload_host.py`, `offload_workspace.py`, `offload_cleanup.py`, `offload_sync.py`, `dispatch_offload.py`, `dispatch_scope.py`, `dispatch_launch.py`, `dispatch_cli.py`, `dispatch_worker.py` |
| worker-run-creation.md | `cli.py`, `cli_parallel.py`, `declare.py`, `runs.py`, `units.py`, `units_*.py`, `route_spawn.py`, `dispatch.py` |
| protected-verification-inputs.md | `config_guard.py`, `scope_gate*.py`, `hosts*.py`, `claims.py`, `units.py`, `unit_rows.py`, `plan_source.py`, `./agent-ops-guard.toml` |
| installer-smoke.md | `./justfile`, `./tests/install-smoke.bash`, `./install.sh`, `./scripts/install.bash`, `codex_*.py`, `./plugin/hooks/grok/install_grok_hooks.sh`, `./plugin/systemd/*` |
| codex-worker-selection.md | `worker_models.py`, `dispatch_worker.py`, `dispatch_hosts.py`, `dispatch_batch.py`, `spawn.py`, `codex_fallback.py`, `quota_select.py` |
| grok-startup-and-dispatch.md | `grok_startup.py`, `grok_screen.py`, `grok_prompt.py`, `herdr_trust.py`, `herdr_panes.py`, `herdr_verify.py`, `herdr_prompt.py` |
| standing-desk-isolation.md | `standing_desk.py`, `cli.py`, `divisions_io.py` |
| receipt-based-clean.md | `clean.py`, `clean_cli.py`, `clean_hold.py`, `clean_idle.py`, `clean_idle_store.py`, `clean_receipt.py`, `clean_sweep.py` |
| build-review-land-pipeline.md | `pipeline.py`, `pipeline_briefs.py`, `pipeline_git.py`, `pipeline_cli.py`, `cli.py`, `dispatch_worker.py` |
| token-cache-telemetry.md | `token_usage*.py`, `garden.py`, `garden_report.py`, `hook.py`, `dispatch_worktree_merge.py`, `cli.py`, `cli_parallel.py`, `./plugin/skills/garden-guardrails/SKILL.md` |
| prebrief-audit.md | `prebrief_audit.py`, `prebrief_sources.py`, `prebrief_repo.py`, `prebrief_receipt.py`, `prebrief_discovery.py`, `cli.py`, `hook.py` |
| suite-integration.md | `quota_select.py`, `dispatch_worker.py`, `dispatch_worktree.py`, `dispatch_context.py`, `division_identity.py`, `folder_trust.py`, `garden_scan.py`, `prebrief_audit.py`, `host_perms.py`, `isolation.py`, `isolation_sprawl.py`, `worker_models.py`, `codex_fallback.py` |
| folder-trust-preapproval.md | `folder_trust.py`, `folder_trust_toml.py`, `dispatch_worker.py`, `dispatch_worktree.py` |
| plugin-scoping.md | `plugin_scope.py`, `plugin_scope_catalog.py`, `plugin_scope_launch.py`, `dispatch_cli.py`, `dispatch_offload.py`, `dispatch_scope.py`, `dispatch_worker.py` |
| bounded-leader-context.md | `list_format.py`, `brief_list_view.py`, `brief_records.py`, `decision_list_view.py`, `handoff_list_view.py`, `events_view.py`, `garden.py`, `garden_prune.py`, `handoff_carry.py` |
| deterministic-cleanup.md | `cleanup.py`, `cleanup_events.py`, `cleanup_state.py`, `cleanup_tmp.py`, `cleanup_worktrees.py`, `cleanup_sessions.py`, `host_config.py`, `clean.py`, `clean_cli.py`, `garden.py`, `garden_report.py`, `./justfile`, `./plugin/systemd/agent-ops-cleanup.*`, `./scripts/install.bash` |
| repository-maintenance.md | `maintenance/cli.py`, `maintenance/core.py`, `maintenance/service.py`, `./plugin/systemd/agent-ops-maintenance.*`, `./scripts/install.bash` |
| host-clean.md | `host_clean.py`, `host_clean_cli.py`, `cli.py` |
| agent-ops-message.md | `message.py`, `message_cli.py`, `message_deliver.py`, `message_idle.py`, `message_walky.py`, `message_guard.py`, `message_shell.py`, `message_composer.py`, `message_receipts.py`, `message_receipt_parse.py`, `message_delivery.py`, `message_stale.py`, `cli.py`, `hook.py`, `wake.py`, `clean.py`, `dispatch.py` |
