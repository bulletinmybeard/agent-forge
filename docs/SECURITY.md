# Security

AgentForge runs a tool-calling agent that can execute shell, SSH, Docker, and SQL. Treat the `agentforge-web` surface as privileged. This page lists the security controls and ends with a [checklist](#before-you-expose-it) for exposing the stack beyond your own machine.

> Experimental project: see the README note! The controls below exist, but review them against your
> own threat model before any internet-facing deploy.

## Authentication

API-key auth is **off by default** (open). Enable it before exposing AgentForge on any untrusted network.

- Script keys live in `security.api_keys` in `config.yaml`. `AGENTFORGE_API_KEYS` replaces that list only when it contains a key; a blank value does not. The WebUI login (`AGENTFORGE_ADMIN_USERNAME` / `AGENTFORGE_ADMIN_PASSWORD`) is separate and also turns the wall on. When either is set, every HTTP and WebSocket request needs a key or a login cookie except `GET /health`, `GET /api/health`, `POST /api/auth/login`, the API reference pages (`/docs`, `/redoc`, `/openapi.json`), the internal worker callbacks, and the two OAuth redirect targets (`/api/connectors/auth/callback`, `/api/film/simkl/callback`) — an external provider redirects the user's browser there and cannot attach a key. Both still require a `state` that matches a login this host started.
- Clients send `Authorization: Bearer agf_...` or `X-API-Key: agf_...`. Browsers pass the key as a `Sec-WebSocket-Protocol` subprotocol or `?api_key=agf_...` (query param shows up in proxy logs / prefer the subprotocol).
- `AGENTFORGE_REQUIRE_AUTH=1` makes the app refuse to boot without keys. Use it on public deploys so an unauthenticated surface can never start by accident.
- The app already **fails closed** when the Docker socket is mounted and no keys are set (the container can control the host, so an open surface there is fatal).
- `AGENTFORGE_ALLOW_INSECURE=1` is an escape hatch that boots open even when the above would abort. Use it only on a trusted network during a transition, and remove it once keys are in place.

Generate a key (the `agf_` prefix is just a recognisable convention):

```bash
echo "agf_$(openssl rand -hex 32)"                                   # openssl
python3 -c "import secrets; print('agf_' + secrets.token_hex(32))"   # Python fallback
```

Add it to `config.yaml` (or set `AGENTFORGE_API_KEYS`, comma-separated, which wins):

```yaml
security:
  api_keys:
    - "agf_<your_generated_key>"
```

Enforcement lives in `app/security.py` (`enforce_auth_policy`).

## Internal worker bridge

`/internal/*` lets the SAQ workers call back into the web app. It is never part of the public API.
Set `AGENTFORGE_INTERNAL_TOKEN` (sent as `X-Internal-Token`) so the web service rejects `/internal/*` requests without it.
Defence-in-depth on top of network isolation and Traefik path exclusion. Use the same value for the web and worker containers.

## Browser sidecar

The sidecar (`agentforge-sidecar`, port `8300`) renders pages in a real browser, so it is a prime SSRF target.

- It binds to `127.0.0.1:8300` on the host (not the LAN); containers reach it over the Docker network.
- `SIDECAR_AUTH_TOKEN` (sent as `X-Sidecar-Token`) gates `/extract*` and the unsubscribe endpoint / `/health` stays open. Empty = auth disabled (only safe when the port is off the LAN).
- It refuses private/loopback/link-local/reserved targets by default. Set `SIDECAR_ALLOW_PRIVATE_URLS=1` only if you deliberately need internal-URL extraction.

## Live browser tests (`@browser`)

Chrome runs on your own machine and can reach your network, so it is limited there:

- `/internal/browser/host` accepts a worker only with `AGENTFORGE_INTERNAL_TOKEN`. Without a token set, it accepts none.
- Every connection of the page goes through a proxy inside the worker. Private, loopback and link-local addresses stay closed until you allow that host for the run. This also covers redirects, scripts and names that resolve to a private address.
- The first change on a host asks you, unless the host is in `browser.allowed_hosts`. "Yes" counts for that host and that browser only. For a private host it counts for one port: a yes for `localhost:3000` does not let `@browser` open or request `localhost:8200`. The page itself may still load things from other ports of that host.
- `browser_secret` sends the password from you to the page. It is not in the answer to the model, the steps or the logs. Stored pictures cover password fields and known passwords. The live view does not: whoever may open the chat sees what the page shows.
- During a takeover your input goes straight to the page and is not stored. The step lists the visited pages without their query. Private addresses stay closed for you too.
- Each browser has an empty profile that is deleted when it closes. Your own Chrome profile is never used.
- Do not run the web app with `--log-level debug` on a machine others can read. The WebSocket library then writes every message to the log, including passwords.
- The connection is `ws://` when `AGENTFORGE_WEB_URL` is `http://`. Passwords and pictures then cross your network unencrypted.

## Privilege escalation (sudo)

There is no on-disk `sudo_password`. When the `shell` tool needs sudo, the password is requested interactively over the `secret.request` / `secret.response` WebSocket pair (masked in the UI, masked `getpass` on the CLI). The value is memory-only — never persisted or logged. Auto-prepending `sudo` to root-targeted file mutations is opt-in via `tools.shell.auto_sudo` (default off), and even then it surfaces the same prompt — elevation is never silent.

## Command permissions (shell / SSH)

AgentForge gates **shell and SSH command strings** through a hybrid policy layer before execution. Structured tools (`write_file`, `code_edit`, etc.,) are not covered here.

**Bootstrap baseline** lives in `config.yaml` under `tools.shell.permissions` and `tools.ssh.permissions` (see `config.example.yaml`). **Runtime overrides** are stored in SQLite and apply globally to all chat sessions — they take effect on the next tool call without a restart.

Policy is **segment-aware**: compound commands (`&&`, `|`, `;`) are split and each segment is evaluated independently. SSH `allowed_hosts` remains a separate host gate; command policy applies only to the remote `command` string.

### Modes

| Mode | Behavior |
|------|----------|
| `confirm` (default) | Hard deny when any segment matches `blocked_patterns`. Otherwise defer to **CommandGuard** (LLM + regex destructive-command detection) and the existing user-confirm flow. |
| `allowlist` | Hard deny when any segment fails `allowed_commands` (first token, after `sudo`/`nice`/…) or `allowed_patterns` (regex). **Skips CommandGuard** — allowed commands run without the destructive confirm dialog. |
| `denylist` | Hard deny when any segment matches `blocked_patterns`. Otherwise allow execution **without** CommandGuard confirm. |

Denied commands never reach CommandGuard or the confirm dialog. In `allowlist` / `denylist` modes, policy errors fail closed (unknown → deny). CommandGuard itself still fails closed in `confirm` mode.

### Configuration

```yaml
tools:
  shell:
    permissions:
      mode: confirm
      allowed_commands: []
      allowed_patterns: []
      blocked_patterns: []
  ssh:
    allowed_hosts: []
    permissions:
      mode: confirm
      allowed_commands: []
      allowed_patterns: []
      blocked_patterns: []
```

**Legacy migration:** older configs may set `tools.shell.allowed_commands` or `tools.shell.blocked_patterns` at the tool root (as in `framework-config.example.yaml`). Those keys are still read when the matching `permissions.*` list is empty. Move them under `permissions.*` so the YAML baseline matches the REST API and Web UI.

### REST API

Mounted at `/api/permissions` (requires API-key auth when `security.api_keys` is set):

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/api/permissions/commands` | YAML baseline, runtime override, and merged **effective** policy per tool (`shell`, `ssh`) |
| `GET` | `/api/permissions/commands/overrides` | Runtime overrides only (`null` when unset) |
| `PUT` | `/api/permissions/commands/overrides` | Upsert overrides: `{shell?: {...}, ssh?: {...}}` |
| `DELETE` | `/api/permissions/commands/overrides` | Delete one override (`?tool=shell`) or all |
| `POST` | `/api/permissions/commands/validate` | Dry-run: `{tool, command, policy?}` → `{action, reason, source}` (`allow` \| `deny` \| `confirm`). Optional `policy` previews unsaved Web UI edits (merged with YAML as if saved). |
| `GET` | `/api/permissions/profiles` | Named profiles (YAML builtins + user SQLite) + `active_profile_id` |
| `GET` | `/api/permissions/profiles/{id}` | One profile |
| `POST` | `/api/permissions/profiles/{id}/apply` | Copy profile → live runtime overrides. Synthetic ids: `__yaml__` (clear overrides → config only), `__blank__` (empty confirm lists to start a new profile) |
| `PUT` | `/api/permissions/profiles/{id}` | Create/update **user** profile (`from_current_overrides` snapshots live policy) |
| `DELETE` | `/api/permissions/profiles/{id}` | Delete user profile (not YAML builtins) |

**Profiles** (Claude/Grok-style presets): define under `tools.command_permission_profiles` in config (e.g. `tight`, `open`). Apply via Web UI, Felix (`felix permissions profile apply`), or the REST apply endpoint. User-saved profiles live in SQLite.

Implementation: `web/server/permissions/api.py`, evaluation: `agentforge/tools/command_policy.py`, profiles: `agentforge/tools/command_permission_profiles.py`.

### Web UI

Open **Command Permissions** from the chat input menu (alongside Profiles / Connectors). The modal:

- Edits runtime overrides per tool (mode, allow/deny lists)
- Shows YAML vs effective policy
- Applies **named profiles** (`tight` / `open` / user-saved / YAML baseline / blank slate)
- Includes a **Test command** validator for the current form (including unsaved edits)

**Save** persists overrides to SQLite; **Reset** clears overrides and restores the YAML baseline.

### Relationship to CommandGuard

Command policy runs **first** in the tool registry (`agentforge/tools/registry.py`). CommandGuard (`tools.shell.guard` in `framework-config.yaml`) applies only when policy returns `confirm`. Use `confirm` mode for the full LLM safety net; use `allowlist` or `denylist` when you want static rules without per-command confirmation.

## Other Stuff

- **SQL** (`@sql`): `readonly` connections are enforced at the transaction level (Postgres `SET TRANSACTION READ ONLY`; MySQL session hook + a never-commit backstop), not just by convention.
- **`shell`**: a command string (`shell=True`). The destructive-command guard fails **closed** (treats unknown as destructive) and refuses to run without a confirmation handler. `action` is a separate argv tool (`shell=False`) and is not covered by this policy.
- **Network / web tools**: `curl_fetch`, `download_file`, `web_fetch_rendered`, and `web_screengrab` validate URLs against SSRF patterns (block link-local, loopback, reserved ranges).
- **Archives**: `archive_extract` validates each member before writing (zip-slip / tar-slip blocked).
- **`notify`**: the `-execute` action is gated behind `tools.notify.allow_execute` (default off).
- **Config viewer**: `/api/configs*` redacts secret values (inline scalars, connection URLs, secret blocks) before returning them.
- **OAuth**: redirect URIs are built from a canonical origin (`AGENTFORGE_PUBLIC_URL` / `PUBLIC_DOMAIN`) rather than spoofable request headers — see [connectors.md](connectors.md).

## Before you expose it

- Set at least one API key or the WebUI admin password, and `AGENTFORGE_REQUIRE_AUTH=1`.
- Remove `AGENTFORGE_ALLOW_INSECURE`.
- Set `AGENTFORGE_INTERNAL_TOKEN` and `SIDECAR_AUTH_TOKEN`, with the same values for the web app and the workers.
- Keep `/internal/*` out of the public routes of your proxy.
- Keep `agentforge-api` (`:8100`) on the LAN, or set keys before you route it.
- Terminate TLS at the proxy. Without it, keys, passwords and chats cross the network unencrypted.
- Set `AGENTFORGE_PUBLIC_URL` if you link accounts through OAuth.
- Review the [command permissions](#command-permissions-shell--ssh) for `shell` and `ssh`.

Every deploy setting is described in `deploy.example.env`.
Deployment topology is in [local-domains.md](local-domains.md).
