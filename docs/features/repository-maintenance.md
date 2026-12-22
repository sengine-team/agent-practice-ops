---
kind: feature
status: active
last_verified: 2026-12-16
actors: [human]
surfaces: [cli, systemd]
---

# Repository maintenance

Agent Ops checks configured GitHub repositories for open issues, upstream changes, dependency findings, and CI results. It uses direct API requests and stores findings locally. A run makes no model calls and changes no remote repository state.

## Agent Index

- **Kind:** feature
- **Status:** active
- **Last verified:** 2026-12-16
- **Read when:** configuring a maintenance check or reviewing its findings.
- **Search terms:** maintenance run, maintenance status, maintenance ack, maintenance.d, GitHub, OSV.

## Sub-features

- `feat.repository-maintenance` (`human` / `cli, systemd`) checks repositories on demand or through an optional daily timer and records review by finding revision.

## How to get to it

Create one `REPO_ID.toml` per repository in `${XDG_CONFIG_HOME:-$HOME/.config}/agent-ops/maintenance.d/`. Use a lowercase letter or digit first in the ID, followed by lowercase letters, digits, underscores, or hyphens. The ID is the file stem. All keys in this example are required.

```toml
schema_version = 1
repo = "example/project"
branch = "master"
upstream = [{ repo = "example/upstream", branch = "master", release_channel = "stable" }]

[issues]
enabled = true

[dependencies]
lockfiles = ["Cargo.lock", "uv.lock"]
updates = ["crates.io:serde", "PyPI:pytest"]
advisory_source = "osv"

[ci]
workflows = [".github/workflows/ci.yml"]
grace_seconds = 900
```

Set `issues.enabled = false` to skip issue checks. Use empty arrays for unused upstreams, lockfiles, update watches, or workflows. Use repo-relative paths for `Cargo.lock`, `uv.lock`, and GitHub Actions workflows. Set `ci.grace_seconds` to a nonnegative integer. Use `GITHUB_TOKEN` or `GH_TOKEN` for GitHub authentication when required. The command prefers `GITHUB_TOKEN`.

## Driving it

```sh
agent-ops maintenance run --repo project --dry-run --json
agent-ops maintenance run --all --json
agent-ops maintenance status --repo project --json
agent-ops maintenance ack --repo project --finding FINDING_ID --revision REVISION
```

1. Preview one repository with `--dry-run`. A preview still contacts configured sources and may create a local lock file. It leaves the stored findings unchanged.
2. Run without `--dry-run` to persist findings. Choose either `--repo ID` or `--all`. The latter reads all TOML files in filename order. Add `--json` to see each repository's resolved `sha`, `incomplete` checks, and finding IDs.
3. Read stored state with `status --json`. It makes no API requests and requires a configured repository with saved state.
4. Review the finding's evidence and pass its stored ID and current revision to `ack`. A changed revision needs a new review. A missing finding or stale revision exits with status 2.

## Gotchas

- The first successful upstream check establishes a baseline. Later checks report changes to branch tips or stable releases. Issue findings track new, changed, and reopened issues.
- Dependency checks read lockfiles at the configured branch tip. They check watched packages for stable updates and supported locked versions for OSV advisories. Unsupported sources can appear as coverage gaps.
- CI checks the latest push run and attempt for each workflow at the resolved commit. It reports a missing run once the commit reaches the configured grace period. Source failures appear in `incomplete` and retain prior findings for checks that could not finish. Inspect the report even when the command exits 0.
- Check state and findings are stored as `REPO_ID.json` under `${XDG_STATE_HOME:-$HOME/.local/state}/agent-ops/maintenance/` on the host that ran the check.
- The optional user timer runs `maintenance run --all` daily at 06:15 local time, with up to ten minutes of random delay. The installer links its units. The operator enables scheduling separately. [Install the maintenance timer](../../README.md#install-for-one-host).
- An all-repository run also checks release drift. It files one brief to `agent-practice` for each drifted or missing release host, and none for an unreachable host. Dispatch to another machine skips a release host that is not current. It warns about, but still offers, a machine that no `release_hosts` entry names. Both checks do nothing before a first release.

## Verification

Run `just test plugin/tests/maintenance` to replay issue revisions, stale acknowledgments, source outages, dependency advisories, and CI checks with simulated API responses. Run `just smoke` to check installer handling of the optional units.
