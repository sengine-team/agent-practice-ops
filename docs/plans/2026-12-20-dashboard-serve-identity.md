---
kind: plan
status: partial
created: 2026-12-20
last_verified: 2026-12-21
---

# Authorize the dashboard by Tailscale Serve identity instead of a bearer

<!-- markdownlint-configure-file {"MD013":{"tables":false}} -->

The dashboard should let the configured operator in through Tailscale Serve without a
bearer token. It should trust Serve's identity headers only on a connection that provably
comes from `tailscaled`. Serve will proxy to a private Unix socket. The dashboard will accept
identity headers on that socket only when the connecting process runs as UID 0, the user
`tailscaled` runs as. Loopback TCP stays bearer-only and drops every `Tailscale-*` header, so
a local process or a browser page that sends lookalike headers to `127.0.0.1` gets nothing.
This plan is the design. Each unit below is its own build dispatch. Nothing here changes
live auth, the install or the Serve config.

## Agent Index

- **Kind:** plan
- **Status:** partial
- **Read when:** changing dashboard authentication, `dashboard serve`, the Serve proxy for the
  dashboard, identity or app-capability headers, the dashboard's same-origin checks, or the
  TUI's dashboard credentials.
- **Search terms:** dashboard auth, Tailscale Serve identity, Tailscale-User-Login,
  Tailscale-App-Capabilities, accept-app-caps, Unix socket, SO_PEERCRED, bearer removal,
  lookalike headers, loopback forgery, operator identity, dashboard rollback.

## What runs today

The dashboard serves on `127.0.0.1:8765` and guards every `/api/` path with an in-memory
bearer that `dashboard serve` prints to stderr (`dashboard_http_app.py`, `Access.allows`).
Static assets need no bearer. `--origin` adds the Serve HTTPS host to the Host allowlist and
names the only non-loopback origin allowed to POST actions (`dashboard_http_actions.py`,
`ActionGateway._same_origin`). A POST with no `Origin` header is accepted.

In the reference setup, `tailscale serve status --json` shows
`workstation.example.ts.net:8447` proxying `/` to `http://127.0.0.1:8765`, tailnet only.
`tailscaled` runs as root. The installed client is Tailscale 1.104.7, whose
`tailscale serve --help` lists `--accept-app-caps` and Unix-socket targets
(`unix:/path/to.sock`).

## What Tailscale Serve guarantees

The official Serve doc, <https://tailscale.com/kb/1312/serve>, read on 2026-12-20, says:

- Serve fills `Tailscale-User-Login`, `Tailscale-User-Name` and `Tailscale-User-Profile-Pic`
  with the requester's identity.
- It does not fill them for traffic from tagged devices.
- When an incoming request already carries those headers or `Tailscale-App-Capabilities`,
  Serve removes them "to avoid header spoofing".
- `--accept-app-caps` names the app capabilities Serve forwards in
  `Tailscale-App-Capabilities`. It needs Tailscale 1.92 or later.
- Serving a Unix socket requires root.
- The protection "limits tampering to only other services running on the Serve device". The
  doc tells backends to listen only on localhost so other users cannot send their own headers.

That last point is the gap this plan closes. Header stripping protects only requests that
pass through Serve. Anything on the host that can reach the backend directly can set any
header. On loopback TCP that includes every local user and any browser page that reaches
`127.0.0.1:8765`.

## Why the trust boundary is a UID-0 peer on a private Unix socket

A loopback TCP listener cannot tell `tailscaled` from any other local process. A Unix socket
can: the kernel reports the connecting process's UID through `SO_PEERCRED`, and the process
cannot forge it.

The dashboard will listen on a second socket, `$XDG_RUNTIME_DIR/agent-ops/dashboard-serve.sock`.
The directory is mode `0700` and the socket `0600`, both owned by the operator's user. Root
can still connect, so `tailscaled` reaches it. On accept, the server reads `SO_PEERCRED` and
closes the connection unless the UID is 0. That refuses the operator's own processes too, so
a same-user script or agent cannot pose as Serve. Only root can forge headers on this path,
and root can already read the dashboard's state.

Browsers cannot open Unix sockets, so a page cannot reach the identity path by connecting to
it directly. A page can still reach it through Serve. Serve attaches the operator's identity
to any request from the operator's device, including a request that a hostile page open in
that browser triggers. The bearer used to stop that. Without it, the cross-site checks in
[Same-origin protections](#same-origin-protections-stay-and-get-stricter-on-the-serve-path)
are the defense, and they apply to every API request, not only POSTs.

The socket has one weakness that remains. The directory belongs to the operator's user, so
a same-user process could unlink the socket, bind its own and receive Serve's traffic. The
UID-0 check stops a process from connecting as a client. It cannot stop one from replacing
the server. That process could already read the dashboard's state files and the bearer from
stderr, so this plan accepts the risk. At startup the server removes any stale socket, binds
a fresh one, and records its inode. A health check refuses to serve if the path's inode or
owner changes. Any root process can also forge headers on this path. That includes commands
run under `pkexec` and a rootful container that has the path mounted.

### Two server instances, with the mode fixed when each is built

Waitress has no per-connection hook for `SO_PEERCRED`, and its `unix_socket` option does not
check peer credentials. Unit 1 therefore runs a small accept loop for the socket that checks
`SO_PEERCRED` before handing the connection to the WSGI app. It keeps Waitress for TCP.
Each listener gets its own `DashboardApplication` and `ActionGateway`, built with a fixed
mode, `identity` or `bearer`, its own Host set and its own allowed origin. No environ value
selects the mode. The socket instance does not accept the `127.0.0.1:*` loopback origin.
On the socket the app ignores `Authorization`. On TCP it never honours identity headers,
whatever the request carries.

| Path | Who can connect | Identity headers | Credential that grants access |
| --- | --- | --- | --- |
| Serve socket | UID 0 only, checked per connection | Trusted as Serve set them | `Tailscale-User-Login` equals the configured operator |
| Loopback TCP `127.0.0.1:<port>` | Any local process | Deleted before the app sees the request | Bearer, as today |

## Only the configured operator gets in

The operator login lives in the local Agent Ops config as `dashboard.serve_operator_login`.
It never enters the repo, a test fixture or a log line. Tests use `operator@example.invalid`.
`dashboard serve --serve-socket` refuses to start without it.

A request on the Serve socket is authorized only when `Tailscale-User-Login` is present and
equal to the configured login under `hmac.compare_digest`. WSGI folds `Tailscale-User-Login`,
`tailscale-user-login` and `Tailscale_User_Login` into the one key
`HTTP_TAILSCALE_USER_LOGIN`, and Waitress joins duplicate headers with `", "`. So the app
reads only that exact key, rejects a value containing a comma, and compares bytes after
undoing the encoding Tailscale uses for non-ASCII values. It ignores `Tailscale-Headers-Info`,
`Tailscale-User-Name` and `Tailscale-User-Profile-Pic`. On TCP the server deletes every
environ key with the prefix `HTTP_TAILSCALE_`, matching by prefix rather than by header name. A missing header means
a tagged device or a misconfigured proxy, and gets 401. Any other login gets 403. The
dashboard never shows the login back in a response body.

App capabilities are an optional second check, not the default. When
`dashboard.serve_app_cap` is set, the dashboard also requires that capability in
`Tailscale-App-Capabilities`, and the operator adds `--accept-app-caps <cap>` to the Serve
command. The dashboard parses `Tailscale-App-Capabilities` as JSON, rejects duplicate keys and
matches the capability name exactly, never by substring. That needs a tailnet policy grant, which is a change outside this host, so it stays
off unless the owner asks for it.

## Every read and write path is covered

On the Serve socket the identity check runs first, before routing, for every path:

- static assets `/`, `/dashboard*.js` and `/dashboard.css`, which today need no credential;
- every `GET /api/v1/...` read route from `dashboard_http_routes.py`;
- `POST /api/v1/actions` and `GET /api/v1/actions/<id>`.

A test walks `_STATIC`, every `Route` and both action routes on the socket and asserts 401
without the header, 403 with another login, and success with the operator. A second test
asserts that a new route added without coverage fails, by comparing the walked set to the
routing tables.

## Same-origin protections stay, and get stricter on the Serve path

The Host allowlist stays. On the socket the only allowed Host is the `--origin` host. The
CSP, `no-store`, `nosniff` and `no-referrer` headers stay on every response.

Every `/api/` request on the socket must pass two checks.

- `Sec-Fetch-Site` must be `same-origin`. A request without it must carry `Origin` equal to
  `--origin`. Cross-site GETs are refused, not only POSTs.
- The request must carry the custom header `X-Agent-Ops-Dashboard: 1`. A cross-site page
  cannot add a custom header without a CORS preflight, and the dashboard answers no
  preflight.

Action POSTs on the socket must also carry `Origin` equal to `--origin`. Today a missing `Origin`
passes, which was safe only because a bearer was also required. Browsers always send
`Origin` on a `fetch` POST, so requiring it costs nothing. The bearer removal is what makes
this change necessary: without it, a cookie-free identity header plus an absent `Origin`
would be the whole defense against cross-site POSTs.

The browser bundle sends `X-Agent-Ops-Dashboard: 1` on every API call. It stops prompting by
location. Instead it calls one read route first and asks for a token only on a 401 with
`WWW-Authenticate: Bearer`. It sends no `Authorization` header when it has no token. Today
`dashboard.js` returns early without a token, and `dashboard_api.js` always sends
`Bearer <token>`. Unit 3 changes both. On the socket a 401 carries no `Bearer` challenge.

## What the local TUI does

The local TUI keeps connecting to `http://127.0.0.1:<port>` with the bearer. Nothing changes
for it. The bearer is still generated per run and printed to stderr.

A TUI on another tailnet device can point at the Serve HTTPS URL instead. Serve adds that
device user's identity, so it needs no token there. `DashboardClient` will accept an empty
token for an `https` base URL and send no `Authorization` header. It still refuses plain HTTP
to anything but loopback. It sends the custom header, and maps a 403 for a wrong login to
`CredentialsRejected` with its own message, not a generic error.

## Rollout and rollback

Units 1 to 3 land code with the Serve socket off by default. Unit 4 is the live switch and is
an owner-run install step, because serving a Unix socket needs root and changes live auth.

Switch on, after units 1 to 3 pass and are installed:

1. Set `dashboard.serve_operator_login` in the local config.
2. Restart the dashboard with `--serve-socket --origin https://<serve-host>:8447`.
3. Run, via `pkexec-queued`, `tailscale serve --bg --https 8447 unix:/run/user/<uid>/agent-ops/dashboard-serve.sock`, spelling out the path because `pkexec` clears `XDG_RUNTIME_DIR`.
4. From another tailnet device as the operator, load the page and run one action. This also
   proves that a root peer connects and that Serve forwards the original `Host`.
5. Confirm these refusals: 401 from a tagged device, 403 for another tailnet user, refusal
   for a wrong `Origin`, for a missing custom header and for a wrong `Host`.

`tailscale serve --bg` keeps its config across reboots. If the dashboard is down or the socket
is gone, Serve returns an error to the browser and grants nothing.

Rollback needs `pkexec`, so doing it from another seat depends on the approval-seat routing.
Record `tailscale serve status --json` before and after each step.

1. Run, via `pkexec-queued`, `tailscale serve --bg --https 8447 http://127.0.0.1:8765`. This
   restores today's proxy, and the browser falls back to the bearer prompt.
2. Optionally restart the dashboard without `--serve-socket`. The loopback listener never
   stopped, so the TUI is unaffected throughout.

## Alternatives rejected

| Option | Why not |
| --- | --- |
| Keep loopback TCP and trust `Tailscale-User-Login` | Any local process or rebinding page can send the header. This is the forgery the owner named. |
| Look up the caller with the LocalAPI `whois` on the remote address | Serve connects from `127.0.0.1`, so the remote address is loopback, not the tailnet peer. |
| Unix socket checked only by file mode | The operator's own processes, including agents, could connect and forge headers. The UID-0 check refuses them. |
| App capability as the only check | Needs a tailnet policy edit off this host, and the user login already identifies the operator. |

## Isolated proof

A stdlib prototype ran on 2026-12-20 with no network, no Serve change and
no install. It served one WSGI app on a `0600` Unix socket in a `0700` directory, checked
`SO_PEERCRED` per connection, and ran a loopback TCP listener that deletes `Tailscale-*`
headers. Results:

| Case | Result |
| --- | --- |
| Unix socket, same-user peer (UID 1000), operator header | Connection refused before HTTP |
| Loopback TCP, operator header, no bearer | 401 |
| Loopback TCP, bearer | 200 |
| Control: trust UID 1000, operator header | 200 |
| Control: trust UID 1000, another login | 401 |
| Control: trust UID 1000, no header | 401 |

The control rows trust the test user's UID only to show the identity check itself works. The
proof did not connect as root, because that needs a polkit dialog. Unit 4's step 4 covers it.

## Complexity budget

This plan commits no code, so its own rows are zero. The implementation adds no module,
no service and no wire format. It adds a second listener inside the existing
`agent_ops.dashboard_http` process and one access mode beside the bearer.

| Item | Budget | Planned | Over by | Reason |
| --- | --- | --- | --- | --- |
| New modules or packages | 0 | 0 | 0 | Changes stay in `agent_ops.dashboard_http`, `agent_ops.dashboard_tui` and `agent_ops.dashboard_web`. |
| New external services or daemons | 0 | 0 | 0 | The socket listener runs in the existing dashboard process. |
| New protocols or wire formats | 0 | 0 | 0 | HTTP/1.1 over a Unix socket, which Serve already speaks. |
| New abstraction layers or wrappers around a framework | 0 | 0 | 0 | One accept loop with a peer check, and an access mode on the existing app. |
| New lines, estimated | 0 | 0 | 0 | Docs only. |

## Library search

not needed: the peer check uses `socket.SO_PEERCRED` from the standard library, header
comparison uses `hmac.compare_digest`, and app capabilities parse with `json`. Waitress,
already the dashboard's server, has a `unix_socket` option but no peer-credential hook, so it
cannot carry the check. Tailscale's Go `tsnet` and LocalAPI `whois` do not apply, because the
dashboard is Python and Serve connects from loopback.

## Units

| id | title | modules | depends_on | skeleton | check |
| --- | --- | --- | --- | --- | --- |
| 1 | Serve-socket listener with peer check: second listener, `SO_PEERCRED` UID-0 gate, socket and directory modes, inode check, `Tailscale-*` stripping on TCP, one app instance per listener | agent_ops.dashboard_http, unassigned | - | yes | `just test plugin/tests/test_dashboard_serve_identity.py plugin/tests/test_dashboard_http.py plugin/tests/test_dashboard_http_actions.py plugin/tests/test_dashboard_tui.py plugin/tests/test_dashboard_tui_actions.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_ready_work_independent.py` |
| 2 | Identity access policy: operator login from config, header folding and duplicates, 401 and 403, every path walked, `Sec-Fetch-Site`, custom header and `Origin` checks | agent_ops.dashboard_http, unassigned | 1 | yes | `just test plugin/tests/test_dashboard_serve_identity.py plugin/tests/test_dashboard_http.py plugin/tests/test_dashboard_http_actions.py plugin/tests/test_dashboard_tui.py plugin/tests/test_dashboard_tui_actions.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_ready_work_independent.py` |
| 3 | Clients without a bearer on Serve: `dashboard_web` probe-then-prompt and custom header, `DashboardClient` empty token for HTTPS and 403 mapping | agent_ops.dashboard_web, agent_ops.dashboard_tui, unassigned | 2 | yes | `just test plugin/tests/test_dashboard_tui_transport.py plugin/tests/test_dashboard_web_identity.py plugin/tests/test_dashboard_http.py plugin/tests/test_dashboard_http_actions.py plugin/tests/test_dashboard_tui.py plugin/tests/test_dashboard_tui_actions.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_ready_work_independent.py` |
| 4 | Live switch, owner-run: config, restart, root `tailscale serve` to the socket, remote checks and rollback recorded, as the owner check in [Rollout and rollback](#rollout-and-rollback) | unassigned | 3 | no | `just test plugin/tests/test_dashboard_http.py plugin/tests/test_dashboard_http_actions.py plugin/tests/test_dashboard_tui.py plugin/tests/test_dashboard_tui_actions.py plugin/tests/test_dispatch_worktree.py plugin/tests/test_ready_work_independent.py` |

## Acceptance contract

```toml
[[unit]]
id = "1"
title = "Serve-socket listener with peer check"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_dashboard_serve_identity.py::test_socket_refuses_non_root_peer"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_dashboard_serve_identity.py::test_tcp_strips_tailscale_headers"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_dashboard_serve_identity.py::test_tcp_instance_never_honours_identity"

[[unit]]
id = "2"
title = "Identity access policy"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_dashboard_serve_identity.py::test_every_path_requires_operator"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_dashboard_serve_identity.py::test_socket_action_requires_origin"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_dashboard_serve_identity.py::test_cross_site_get_and_post_refused"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_dashboard_serve_identity.py::test_duplicate_or_folded_login_rejected"

[[unit]]
id = "3"
title = "Clients without a bearer on Serve"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_dashboard_tui_transport.py::test_https_without_token"

[[unit.check]]
kind = "pytest"
node = "plugin/tests/test_dashboard_web_identity.py::test_prompts_only_after_bearer_challenge"

[[unit]]
id = "4"
title = "Live switch"

[[unit.check]]
kind = "manual"
reviewer = "owner"
```
