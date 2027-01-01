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

- **Agent** (`@agent`): a tool-calling loop over files, shell, Docker, Git, SSH and the web. It recovers from errors, asks before destructive steps, and can hand parts of a prompt to [sub-agents](docs/tools.md#sub-agents).
- **RAG** (`@qdrant`): index OpenAPI and SQL schemas, source code, docs and transcripts into Qdrant, then ask questions over them.
- **Knowledge Database**: notes, snippets, cheatsheets and attached documents with semantic search.
- **Plan and build** (`@plan`, `@build`, `@review`, `@coding`): investigate a repo, approve a written plan, let workers execute it, undo it if needed. Reviews are read-only.
- **Investigate** (`@discover`, `@logs`, `@research`, `@search`): diagnose a system with curated [playbooks](docs/modes.md#playbooks-discover), read logs, or research the web.
- **Web pages and browser tests** (`@design`, `@browser`): build a page next to the chat, or test a website in a temporary Chrome and export the run as a Python, JavaScript or TypeScript test.
- **Scheduled work** (`@scheduler`, `@monitor`): recurring jobs, and watching a website for changes.
- **Connectors**: Gmail, Drive, BigQuery, YouTube, GitLab and GitHub as agent tools, with several accounts each.
- **Backends**: Ollama (local + cloud relay), AWS Bedrock, and any OpenAI-compatible API, chosen per role. One setting switches the whole stack.
- **Extensible**: add [your own tools](docs/plugin-authoring.md) without forking, define custom agents in YAML, or call tools over REST without an LLM.

All modes are listed in [docs/modes.md](docs/modes.md), all tools in [docs/tools.md](docs/tools.md).

## Run it locally

You need Docker (with Compose) and an LLM backend.
The default backend is [Ollama](https://ollama.com). **When the Ollama provider is selected (the default), Ollama must be running on the same host as the stack** (your Mac for a local deploy, the remote box for a remote one) and be reachable by the containers at `host.docker.internal:11434`, which means it has to listen on `0.0.0.0`, not just `127.0.0.1`:

```bash
OLLAMA_HOST=0.0.0.0:11434 ollama serve     # or set OLLAMA_HOST=0.0.0.0 for a brew/launchd service
```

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

The full stack is seven containers. On a MacBook you can run just the agent, web app + one SAQ worker (+ Redis, + Qdrant) with in-process tool dispatch:

```bash
scripts/deploy-local.sh --preset light
```

Put repeatable local settings in `deploy.local.env` (copy from `deploy.local.example.env`) — preset, plus `AGENTFORGE_QDRANT=host` / `AGENTFORGE_REDIS=host` to reuse services you already run (`brew services`), or `AGENTFORGE_QDRANT=off` to skip the vector DB. It's local-only and kept separate from the remote `deploy.env`. Without Qdrant, RAG/`@qdrant`/semantic-memory are off (the agent still works); without a web-search key, `@search` is simply unavailable. See [Stack architecture -> Deployment presets](docs/architecture.md#deployment-presets-light-vs-full).

## Configuration

`config.yaml` holds app settings, `framework-config.yaml` holds backends, credentials and named profiles, and `profiles/providers/*.yaml` says which models to use. All are gitignored; start from the committed `*.example.yaml` templates.

[docs/configuration.md](docs/configuration.md) covers provider profiles, size caps and your own model instructions.

## Authentication

API-key auth is **off by default** (open). Turn it on before exposing AgentForge on a public host, since the agent can run shell, SSH, and Docker.

[docs/SECURITY.md](docs/SECURITY.md) shows how to create a key and has a [checklist](docs/SECURITY.md#before-you-expose-it) for public deploys.

## Documentation

| I want to ...                   | Read                                                                                               |
| ------------------------------- | -------------------------------------------------------------------------------------------------- |
| understand how it fits together | [Architecture](docs/architecture.md): services, ports, data stores, request flow. **Start here.**  |
| configure models and limits     | [Configuration](docs/configuration.md)                                                             |
| deploy behind my own domains    | [Custom local domains](docs/local-domains.md)                                                      |
| secure it                       | [Security](docs/SECURITY.md)                                                                       |
| know what I can ask for         | [Modes](docs/modes.md) and [tools](docs/tools.md)                                                  |
| link Google, GitLab or GitHub   | [Connectors](docs/connectors.md)                                                                   |
| index my own data               | [Chunking and indexing](chunking/README.md)                                                        |
| build a client                  | [HTTP API](docs/api.md) and [examples](docs/api-examples.md)                                       |
| add tools or change prompts     | [Tools and private overlays](docs/plugin-authoring.md), [instruction markdown](markdown/README.md) |
| work on AgentForge itself       | [Development](docs/development.md)                                                                 |

The full index is in [docs/README.md](docs/README.md).

## Pre-release code review

The changes for the current unreleased version were reviewed by **Claude Opus 5** (Anthropic), run through [Claude Code](https://claude.com/claude-code), on 2026-10-24.

Scope was the diff for that release, not the whole codebase: dead code, the new tool and API surfaces, type and lint conformance, test coverage, and whether the README and CHANGELOG matched what shipped. What came out of it is in the [CHANGELOG](CHANGELOG.md).

This is one review pass by one model on one diff, not an audit or a security guarantee — see the note at the top of this README about what AgentForge is. Findings were verified and fixed by hand before release.

## License

MIT, see [LICENSE](LICENSE).
