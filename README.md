# AgentForge

[![CI](https://github.com/bulletinmybeard/agent-forge/actions/workflows/ci.yml/badge.svg)](https://github.com/bulletinmybeard/agent-forge/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/bulletinmybeard/agent-forge?display_name=tag&sort=semver)](https://github.com/bulletinmybeard/agent-forge/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![ty](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ty/main/assets/badge/v0.json)](https://github.com/astral-sh/ty)
[![Docker](https://img.shields.io/badge/stack-Docker%20Compose-2496ED?logo=docker&logoColor=white)](./docker-compose.yml)
[![Code review: Claude Opus 5](https://img.shields.io/badge/code%20review-Claude%20Opus%205-D97757?logo=claude&logoColor=white)](#pre-release-code-review)

<!-- prettier-ignore -->
> [!NOTE]
> **Experimental: a personal learning project.**
> AgentForge is active and rough in places, and not fully covered by tests.
> I built it to learn how AI fits into my daily work, and how coding agents like Gemini CLI, Codex, and Claude Code work under the hood: how they decide which tools to call, how they manage chat history and context, and where the sharp edges are.
> Expect breaking changes. Treat it as a sandbox, not a product.

AgentForge is a self-hosted AI agent and RAG platform.
It indexes your code, docs, and data into a vector store and answers questions over them, runs a tool-calling agent (filesystem, shell, Docker, Git, SSH, web, ...), and drives multi-step pipelines, all over pluggable LLM backends selected per task.

It runs as a **Docker Compose stack**.
The full stack is the chat backend, RAG API, queue workers, Qdrant, Redis, and scraper sidecar. A [light preset](#light-mode) trims it to the chat backend + one worker for MacBook use.

## Built on AgentForge

These projects use AgentForge as their backend and don't run without it:

- [agent-forge-webui](https://github.com/bulletinmybeard/agent-forge-webui): a React SPA chat front-end supporting all agent modes, tool calls, and connectors in one UI, with the agent's think > act > observe loop streamed.
- [agent-forge-ask-page](https://github.com/bulletinmybeard/agent-forge-ask-page): a Chrome side-panel extension — pick any element or scan the whole page, then ask an LLM to extract, summarise, list, translate, or audit it, with real tool calls (web fetch, file download).
- [agent-forge-felix](https://github.com/bulletinmybeard/agent-forge-felix): an autonomous diagnose -> fix -> verify CLI agent for operational problems (Docker, disk, HTTP).

## Features

- **Backends**: Ollama (local + cloud relay), AWS Bedrock, and any OpenAI-compatible API (DeepInfra, OpenRouter, ...). Selected per role via named profiles. Switch the whole stack with one `provider_override`.
- **Agent loop**: think -> act -> observe with tool calling, error recovery, optional web-search escalation, and per-session profile overrides (`overrides.profiles`). Live events name the model call (model, context size, fallback) and the quiet stages around it: profile routing, parallel planning and synthesis, the `@coding` planner and extractor, prompt rewrite, and `@review` specialists. A rewritten `shell` command is what the tool card stores (`tool.call.revised`). In split mode the prompt describes the worker that runs `shell`, not the container that built it. Pasted text that only needs reformatting or translation stays in chat. A pasted path list asked for as markdown links is answered without a model. Thinking models: fence-aware `<think>` strip + native Ollama thinking; empty/plan-fragment answers get one nudge instead of ending the run.
- **`@plan` / `@build`**: investigate a repo, write a markdown plan, approve it, then execute with queued workers. Undo/redo from an apply bundle next to the plan. **`@review`**: read-only code review written to disk (`single` / `deep` / `classic`).
- **`@film`**: TMDB lookup, local `film_db` library, recommend-similar (Qdrant optional).
- **Tools**: filesystem, shell, pinned `action` templates (`shell=False`), system info, Docker, Git, SSH, archives, network diagnostics, web search/fetch/render, media, code editing, macOS notifications, **Apple Reminders** (list/create/edit/complete/delete via `remindctl`), **OpenRouteService trips** (`@trip` / `@tripplanner`: geocode, driving/walking directions, POIs, published Leaflet map), and more. Shell/SSH commands can be gated by allowlist, denylist, or confirm policy (config + runtime API). A mode's or custom agent's tool list is enforced in the registry, so a tool outside it is refused before it runs, not just left out of the prompt. `action` is on an agent only when that agent's tool list names it.
- **Web search and fetch**: Ollama, Brave, or Tavily, each configured in its own block with `enabled` / `api_key` / `max_results`. A rate-limited search provider is put on a Redis-backed cooldown and the chain falls through to the next one. `web_fetch` does not fall through: a failed URL is final. Pass `query` to get the matching sections instead of the whole page. Pages come back as article markdown, and a cap cuts on a heading. `web_fetch_scrapling` GETs a page directly (browser TLS impersonation, no JavaScript) and returns markdown; `web_fetch_rendered` is the headless-browser path for SPAs.
- **RAG**: index OpenAPI/SQL schemas, source code, docs, and transcripts into Qdrant. Query with refinement, reranking, and dedup.
- **Knowledge Database**: personal store for notes, references, documentation, attached documents, cheatsheets, and snippets. One-call ingest, semantic search, tag faceting, and smart updates (re-embeds only when content changes). Multi-collection routing (`X-Knowledge-Collection` header) separates the KB SPA, AgentForge Notes, and AgentForge Email into independent Qdrant collections. Original attachment files (PDFs, etc.) are stored alongside extracted text and downloadable via the API.
- **Direct tool run**: IDE clients (e.g. IntelliJ Quality) can call allowlisted tools (`linter_run`, `test_runner`, …) over REST without an agent/LLM loop, on the same tools worker as chat.
- **Connectors**: link external accounts as agent tools. Gmail, Drive, BigQuery, and YouTube through one Google OAuth client, plus GitLab and GitHub via personal access tokens. Multi-account, in-process, read-only by default.
- **Pluggable**: add your own tools via a `register(registry)` entry point. No fork needed.
- **Pipelines**: typed multi-step runner, parallel fan-out, and discovery.
- **Playbooks**: curated command-combinations + Jinja2 output templates for known diagnostic cases, matched semantically against the query. When one hits, `@discover` runs the vetted commands instead of inventing probes, and its template pre-structures the findings.

## Documentation

Operator guides live in [`docs/`](docs/README.md):

- [Stack architecture](docs/architecture.md): how the containers fit together: services, ports, worker localities, data stores, request flow, and **SQLite Alembic migrations**. **Start here.**
- [HTTP API](docs/api.md): REST + the `/ws/chat` agent WebSocket, memory endpoints, the Knowledge Database (`/knowledge/*`), session recap, session debug (`/api/debug/sessions/{id}`), direct tool-run, **trip maps** (`/trips/{uuid}`), and the live OpenAPI spec.
- [Modes](docs/modes.md): the `@mode` prefixes (built-in modes including `@plan` / `@build` / `@review`, custom agents, connectors) and when to use each.
- [Tools](docs/tools.md): every built-in agent tool by category, plus locality and confirmation gates.
- [Chunking and indexing into Qdrant](chunking/README.md): the mappers (OpenAPI, SQL/tbls, live DB, code, CLI docs, Markdown), the index pipeline, the `/indexer/*` + `/search/*` endpoints, and dedup/drift QA.
- [Deploying with custom local domains](docs/local-domains.md): running the stack behind Traefik, the `deploy.env` knobs, and the split-host worker.
- [Connectors](docs/connectors.md): linking external accounts. The unified Google OAuth connector (Gmail, Drive, BigQuery, YouTube) and the GitLab and GitHub token connectors.
- [Authoring tools and private overlays](docs/plugin-authoring.md): adding private tools, the `AGENTFORGE_TOOL_PLUGINS` seam, and the local overlay files.
- [Instruction markdown](markdown/README.md): the `skills/`, `custom-agents/`, and `playbooks/` markdown you edit to tune agents without touching Python.
- [Security](docs/SECURITY.md): auth, sidecar/internal tokens, interactive sudo, SSRF and read-only guards, and **shell/SSH command permissions** (modes, runtime overrides, named **permission profiles**).

## Run it locally

You need Docker (with Compose) and an LLM backend.
The default backend is [Ollama](https://ollama.com). **When the Ollama provider is selected (the default), Ollama must be running on the same host as the stack** and your Mac for a local deploy, the remote box for a remote one — and reachable by the containers at `host.docker.internal:11434`, which means it has to listen on `0.0.0.0`, not just `127.0.0.1`:

```bash
OLLAMA_HOST=0.0.0.0:11434 ollama serve     # or set OLLAMA_HOST=0.0.0.0 for a brew/launchd service
```

`decide` (Clef) uses `POST /v1/systemone` on that server, not `/api/chat`. `clef:cloud` needs Ollama **0.40.6** or later. The route has existed since 0.35.0. An older server returns `404 page not found` and Clef never runs.

Pull the models your profiles reference. To run on a cloud backend instead (Bedrock, DeepInfra, OpenRouter), point the providers at it in `framework-config.yaml` and then you don't need Ollama for prompts at all. Note embeddings default to local Ollama, so move those to a cloud embedder too if you want to skip Ollama entirely.

```bash
git clone https://github.com/bulletinmybeard/agent-forge.git
cd agent-forge
scripts/deploy-local.sh          # builds + starts the whole stack
```

The agent backend (WebSocket + REST) is then on **http://localhost:8200** and the RAG API on **http://localhost:8100** (health at `/api/health`).
This repo ships no frontend. Connect a WebSocket client to `/ws/chat`, or build a SPA into the web image to have it served from `:8200`.
Tear down with `scripts/teardown-local.sh` (data preserved unless you pass `--volumes`).

The script seeds `config.yaml` + `framework-config.yaml` from the committed examples on first run. Edit them to point at your backends.

### Light mode

The full stack is eight containers. On a MacBook you can run just the agent, web app + one SAQ worker (+ Redis, + Qdrant) with in-process tool dispatch:

```bash
scripts/deploy-local.sh --preset light
```

Put repeatable local settings in `deploy.local.env` (copy from `deploy.local.example.env`) — preset, plus `AGENTFORGE_QDRANT=host` / `AGENTFORGE_REDIS=host` to reuse services you already run (`brew services`), or `AGENTFORGE_QDRANT=off` to skip the vector DB. It's local-only and kept separate from the remote `deploy.env`. Without Qdrant, RAG/`@qdrant`/semantic-memory are off (the agent still works); without a web-search key, `@search` is simply unavailable. See [Stack architecture -> Deployment presets](docs/architecture.md#deployment-presets-light-vs-full).

## Service stack

The full stack (default `full` preset). The [light preset](#light-mode) runs only `agentforge-web` + one SAQ worker (+ Redis/Qdrant):

| Service                 | Port     | Role                                                     |
| ----------------------- | -------- | -------------------------------------------------------- |
| `agentforge-web`        | `8200`   | Chat WebSocket + REST + agent runners + trip maps (the entrypoint).  |
| `agentforge-api`        | `8100`   | RAG indexing + vector search (LAN-only).                 |
| `agentforge-sidecar`    | `8300`   | Hardened browser extraction for stealthy web fetches.    |
| `qdrant`                | `6333`   | Vector database.                                         |
| `redis`                 | internal | Tool cache, SAQ queues, audit streams, pub/sub.          |
| SAQ workers + dashboard | `8086`   | Run the agent/tool jobs. The dashboard shows the queues. |

See [docs/architecture.md](docs/architecture.md) for how it all connects, and [docs/local-domains.md](docs/local-domains.md) for deploying behind a proxy.

## Configuration

`config.yaml` holds app settings (Qdrant, search, memory, per-mode toggles, the API-key list).
`framework-config.yaml` holds backends, credentials, and named profiles. Provider-specific model profiles live under `profiles/providers/*.yaml`.
All of these are gitignored; copy them from the committed `*.example.yaml` templates.
Environment variables override matching keys (`OLLAMA_HOST`, `DEEPINFRA_API_KEY`, `AGENTFORGE_PROVIDER`, ...).
Optional prompt refinement (rewrite the opening prompt for clarity before it runs) is off by default — see `prompt_refinement` in `config.yaml` and [docs/modes.md](docs/modes.md#prompt-refinement-optional).

Size and count caps are config, not code. `tool_output:` caps a single tool result per run type (`0` = no cap; a custom agent can set its own `max_tool_output`). `limits:` covers history, file, web, mail, cache, and log caps. Both live in `framework-config.yaml`; a restart applies changes.

### Provider profiles

Copy the providers you actually use:

```bash
cp profiles/providers/ollama.example.yaml profiles/providers/ollama.yaml
```

**`ollama.yaml` is the minimum** — Ollama is the default provider and the base layer every capability tier falls back to. The cloud providers (`bedrock`, `deepinfra`, `openrouter`) are optional; only create those if you set `AGENTFORGE_PROVIDER` (or `ai.provider_override`) to one of them. With only `ollama.yaml` present, `/api/providers` lists Ollama as the sole provider — fully functional. The loader skips `*.example.yaml` templates, so they sit harmlessly next to your real configs.

## Authentication

API-key auth is **off by default** (open).
Set one or more keys to require them on every HTTP + WebSocket request. Do this before exposing AgentForge on a public host, since the agent can run shell, SSH, and Docker.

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

Clients send the key as `Authorization: Bearer agf_...` or `X-API-Key: agf_...`.
Browsers (which can't set WebSocket headers) pass it as a `Sec-WebSocket-Protocol` subprotocol or `?api_key=agf_...`.
`/health`, internal worker callbacks, and the two OAuth redirect targets
(`/api/connectors/auth/callback`, `/api/film/simkl/callback`) are exempt — the provider sends the
user's browser there with no key. Those two are still tied to a `state` issued by this host.

For public deploys, `AGENTFORGE_REQUIRE_AUTH=1` refuses to boot without keys (and the app already fails closed when the Docker socket is mounted with none)! `AGENTFORGE_ALLOW_INSECURE=1` is the trusted-network escape hatch. See [docs/SECURITY.md](docs/SECURITY.md) for the full checklist and [deploy.example.env](deploy.example.env) for every knob.

### Model instructions

`user_context` in `config.yaml` points at a Markdown file (default `user_context.md`, gitignored; start from `user_context.example.md`). That file is the admin user's instructions. It is appended to that caller's system prompt, and a `Name:` line is the first name on `GET /api/welcome`. The file is read when the prompt is built, so an edit on disk shows up on the next run.

Another signed-in user does not receive that file. Their text is the `instructions` column on their user row, edited from the WebUI Account page (`GET` / `PUT /api/auth/instructions`). An empty value sends nothing, and the greeting has no first name. A save never writes `user_context.md`. With no caller, the file is used. While an admin is impersonating, the target user's text is the one that is injected.

## Custom tools

Add your own tools without forking: expose a `register(registry)` function and advertise it under the `agentforge.tools` entry-point group (or point `AGENTFORGE_TOOL_PLUGINS` at it).
Full guide: [docs/plugin-authoring.md](docs/plugin-authoring.md).

## Development

```bash
pip install -e .            # production (framework + full service stack)
pip install -e ".[dev]"     # production + ruff, ty, pytest

ruff check .                # lint
ruff format --check .       # formatting
ty check                    # type check (phased scope; see pyproject.toml)
pytest                      # tests

python -m web.server.database.cli upgrade-all
python -m web.server.database.cli applied --database chat   # revision + filename log
```

CI runs lint, format, type check, and build + smoke on pull requests (`.github/workflows/ci.yml`).

Schema changes belong in Alembic revision files under `web/server/database/migrations/` (chat/canvas) or `web/server/prompt_lab/database/migrations/` — see [architecture → SQLite schema](docs/architecture.md#sqlite-schema-alembic).

To exercise the framework directly without the Docker/web stack, see the [sandbox harness](sandbox/README.md): a short Python script driving `AIClient` / `ToolRegistry` / the agent loop against your Ollama.

### Pre-release code review

The changes for the current unreleased version were reviewed by **Claude Opus 5** (Anthropic), run through [Claude Code](https://claude.com/claude-code), on 2026-10-24.

Scope was the diff for that release, not the whole codebase: dead code, the new tool and API surfaces, type and lint conformance, test coverage, and whether the README and CHANGELOG matched what shipped. What came out of it is in the [CHANGELOG](CHANGELOG.md).

This is one review pass by one model on one diff, not an audit or a security guarantee — see the note at the top of this README about what AgentForge is. Findings were verified and fixed by hand before release.

## License

MIT, see [LICENSE](LICENSE).
