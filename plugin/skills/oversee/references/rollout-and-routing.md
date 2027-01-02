# Rollout, ready-work, outage tracking, and dispatch reference for `oversee`

On-demand reference for [SKILL.md](../SKILL.md).

## Ready-work checks

Account for every item in a ready-work notice:

- Cite active work with `agent-ops handoff ack --dispatched ID` and exact file holds with `--hold ID`.
- For each other waiting item, record an open decision brief titled `Ready-work check <fingerprint>`:
  - Line 1 is only the notice's `ready-work:<division>:<fingerprint>` key, unquoted.
  - Add one `defer REASON REFERENCE ITEM` line per item, copying `ITEM` verbatim.
  - Valid `REASON` values:
    - `dependency` — paired with an unfinished handoff or blocker.
    - `capacity` — paired with an admitted queue ID.
    - `authority` — paired with an open decision.
    - `worker` — paired with an active build.
  - State what unblocks each item and recheck when that changes. Preserve explicit holds. A snapshot key never covers unrelated work.

## Live rollout milestones

For a live request, pass `--live-host HOST` on `agent-ops handoff add` for each target host (for an existing order, record its first milestone for each target). Record each stage with:

```sh
agent-ops handoff rollout ID HOST STAGE FULL_SHA EVIDENCE
```

| Stage | Required evidence |
| --- | --- |
| `merged` | Landing commit / merge receipt. |
| `installed` | Installed revision on `HOST`. |
| `verified` | Observed running behavior on `HOST` (timers, resident processes, restart receipts as applicable; see [maintain-verification-skill](../../maintain-verification-skill/SKILL.md#6-post-release-verification-mode)). |

Keep the handoff open on any missing evidence. Source-only requests end at the agreed source milestone.

## Tracking blocking external outages

When an external outage stalls an owner goal or held retry:

1. Check the provider's official status page or API promptly for the affected component (e.g., Sigstore Rekor, TestPyPI, PyPI, GitHub Actions, or an upstream API).
2. Update the owner in the division desk without waiting to be asked: include source, check timestamp, reported status, any published recovery ETA, and blocked work. Say explicitly if no ETA is published or status does not confirm the outage.
3. If degraded or recovery is unconfirmed, schedule a read-only follow-up using an available wakeup or reminder (using the provider's next update time or a concrete check time). Record it in the blocker brief and carry it into any rotation handoff.
4. Report status changes and recovery proactively, keep any owner-imposed hold in force after recovery, and follow existing authorization for retrying or publishing.

## Dispatching workers, batches, chats, and releases

- **Single ad-hoc or standing task (no `plan.md` needed):**
  ```sh
  agent-ops dispatch <repo> "<concise task brief>" --mode build|investigate|review|garden|release [--interactive] [--kind agy|codex|claude|grok] [--strength light]
  ```
  - See `agent-ops dispatch --help` for build scope and design options.
  - Omit `--kind` for quota-based selection (falls back to the overseer's engine if unavailable).
  - If automatic folder trust stalls, confirm the prompt with `herdr agent read <agent> --source visible`, approve folder trust with `herdr agent send-keys <agent> y enter` (or `enter`), then send the brief. Escalate hooks review, login/auth, and other prompts to the owner.
- **Parallel batch submission (`dispatch-batch`):**
  - Pipe a JSON array of argument arrays to `agent-ops dispatch-batch`, e.g.:
    `[["repo","Inspect A","--mode","investigate"],["repo","Review B","--mode","review"]]`
  - Read every indexed result, distinguish queued tasks from launched tasks, retain queue IDs, and never retry a successful sibling because another row failed.
  - For a bounded build, repeat `--write-path PATH` for each exact repo-relative file (including both ends of a rename), declare plan/unit IDs, and preserve shared dependencies.
  - Serialize only shared edits or unmerged prerequisites (check `agent-practice-sprawl.toml` for module boundaries).
- **Time-boxed build orders (`standing <length>` in `agent-ops handoff list`):**
  - For an explicit `--run <length>` order, run from the target repo:
    ```sh
    agent-ops start <length> --title "<short>" "<goal>" --plan <plan.md> --tick --handoff <handoff-id>
    ```
  - When a linked batch ends and ready items remain, start the next requested batch; close with `agent-ops handoff done <handoff-id>` when complete. For a time-boxed batch requested directly by the owner without a handoff, omit `--handoff` and record unit dependencies in `## Units` (merging via `agent-ops integrate`).
- **Owner chats:** Use `agent-ops chat <subject> [--kind KIND] [--model MODEL]` (or `--from-brief <id>`) in `chat` for threads unrelated to the queue. Chats deliver orders via `agent-ops handoff add` and wake `oversee` via `agent-ops message oversee` (`brief add` prints a no-wake reminder). Reserve `--interactive` for repo build work.
- **Owner-approved release (`--mode release`):**
  - Use `--mode release` only after the owner explicitly approves a release and names the repo, tag, and commit:
    ```sh
    agent-ops dispatch <repo> "Release <tag>" --mode release --allow-tag <tag>@<commit> --allow-push <remote> refs/tags/<tag>
    ```
  - The isolation guard permits only creating that tag at that commit and pushing that ref; force-push, `--tags`, `gh release`, publish, `sudo`, and `pkexec` remain blocked.
  - Verify `just ci` and any repo-local release checklist pass at `<commit>` before tagging/pushing, then verify the deployed artifact in read-only post-release mode via [maintain-verification-skill](../../maintain-verification-skill/SKILL.md#6-post-release-verification-mode). Never use release mode for routine builds or widen a grant beyond what the owner named. Read-only tag queries (`git tag --contains`) work in every session without a release worker.
- **Clean dispatch worktree removal carve-out:** A worker removes a clean dispatch worktree whose `HEAD` equals its base and that no live process uses as `cwd`, along with its branch, idle shell pane, and `dispatch-worktrees.json` record, via `git worktree remove` and `git branch -d` without `--force`; do not ask the owner.
