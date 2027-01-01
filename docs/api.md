# HTTP API

AgentForge is a headless backend, so the REST + WebSocket API is the whole surface.
It runs as two FastAPI apps with different exposure:

| App              | Module              | Port   | Exposure                                                      |
| ---------------- | ------------------- | ------ | ------------------------------------------------------------- |
| `agentforge-api` | `app/main.py`       | `8100` | RAG indexing + search + Knowledge Database. LAN-only.         |
| `agentforge-web` | `web/server/app.py` | `8200` | Chat WebSocket + REST + agent runners + trip maps. The public entrypoint. |

## Live reference

Both apps auto-generate an interactive OpenAPI spec. That is the canonical, always-current reference:

- `agentforge-web`: `https://<host>/docs` (Swagger UI) and `/openapi.json`.
- `agentforge-api`: `http://<host>:8100/docs` and `:8100/openapi.json` (LAN).

The WebSocket endpoints (`/ws/chat`, `/ws/botty`) do not appear in OpenAPI. It has no representation for WebSocket operations.
They're documented under [The agent WebSocket](#the-agent-websocket-wschat) below.

This page is a hand-written orientation: it details the core developer surfaces and tabulates the rest.
Endpoints under `/internal/*` are a LAN-only worker bridge and are not part of the public API.

## Authentication

Auth is off by default (open). Once an API key or the WebUI admin password is set, every HTTP and WebSocket request needs a key or a login cookie. [SECURITY.md](SECURITY.md#authentication) lists the few exceptions and shows how to create a key.

- HTTP: send `Authorization: Bearer agf_...` or `X-API-Key: agf_...`.
- WebSocket: browsers can't set headers, so pass the key as a `Sec-WebSocket-Protocol` subprotocol or a `?api_key=agf_...` query param.

---

# agentforge-api (:8100): RAG search + indexing

The knowledge-base API: index prepared chunks into Qdrant and query them, plus the
personal Knowledge Database for user-created entries.
LAN-only. Don't expose it to the internet.

## Search

| Method | Path             | Purpose                                                                     |
| ------ | ---------------- | --------------------------------------------------------------------------- |
| POST   | `/search`        | Raw vector search. Qdrant similarity scores, no LLM.                        |
| POST   | `/search/smart`  | Intent-aware: LLM query refinement, then search + re-rank.                  |
| POST   | `/search/answer` | Full RAG: refine -> embed -> search -> score-gate -> re-rank -> LLM answer. |

All three take the same JSON body (`SearchRequest`):

```jsonc
{
  "query": "how do I authenticate?", // required
  "limit": 8, // optional, default from config
  "score_threshold": 0.5, // optional cosine floor
  "source_type": "openapi", // optional filters ...
  "source_name": "my-api", // single source
  "source_names": ["a", "b"], // or several
  "chunk_type": "endpoints",
  "domain_group": "...",
  "document_name": "...",
  "session_id": "...", // optional, for logging
}
```

`/search/answer` returns `{ query, answer, results, count, intent }`, where `intent` carries the refined query, best score, the relevance threshold, and whether it fell back to general knowledge.

## Indexing

| Method | Path                             | Purpose                                                                                    |
| ------ | -------------------------------- | ------------------------------------------------------------------------------------------ |
| GET    | `/indexer/sources`               | List discovered sources + chunk counts.                                                    |
| GET    | `/indexer/documents`             | List unique document names.                                                                |
| POST   | `/indexer/index/{api_name}`      | Index one source. Query: `version`, `clean`, `source_type`, `batch_size`, `embed_timeout`. |
| POST   | `/indexer/index-all`             | Index every discovered source. Query: `clean`.                                             |
| POST   | `/indexer/upload/{api_name}`     | Upload client-supplied chunks (JSON body), write them to the chunks dir, then index in the background. Returns immediately; poll `/indexer/collection` for the resulting count. Body: `source_type`, `version`, `clean`, `chunks[]`. |
| GET    | `/indexer/collection`            | Qdrant collection metadata (point count, status; status may be `degraded`/`error` if Qdrant is reachable but its full info is unavailable). |
| DELETE | `/indexer/collection/{api_name}` | Delete all points for a source.                                                            |
| GET    | `/indexer/dedup/report`          | Scan for near-duplicate chunk pairs.                                                       |
| GET    | `/indexer/dedup/drift`           | Doc-vs-code drift report (stale docs).                                                     |

See [the chunking guide](../chunking/README.md) for the mappers, the chunk format, the pipeline, and config keys.

## Knowledge Database

Personal knowledge entries (notes, references, documentation, attached documents, cheatsheets, and code snippets).
Stored in dedicated Qdrant collections, separate from the RAG collection.

### Multi-collection routing

Three collections are maintained by default:

| Collection             | Config key                           | Default              | Used by              |
| ---------------------- | ------------------------------------ | -------------------- | -------------------- |
| Knowledge Base (SPA)   | `knowledge.collection_name`          | `knowledge_entries`  | KB SPA (default)     |
| AgentForge Notes       | `knowledge.notes_collection_name`    | `kb_note_entries`    | Notes macOS app      |
| AgentForge Email       | `knowledge.mail_collection_name`     | `kb_mail_entries`    | Email macOS app      |

Clients select a collection by sending the `X-Knowledge-Collection` header with the collection name. When omitted, the default collection (`knowledge_entries`) is used. WebSocket sessions with `source=notes` or `source=mail` auto-scope `kb_search` to the notes or mail collection.

### Content types

`note`, `reference`, `documentation`, `document`, `cheatsheet`, `snippet`

| Type              | Typical use                                              |
| ----------------- | -------------------------------------------------------- |
| `note`            | Free-form notes and short observations                   |
| `reference`       | Bookmarks, URLs, and pointers to external resources      |
| `documentation`   | How-to guides, runbooks, and explanatory prose           |
| `document`        | Attached files and multi-page content (use with `parent_id`) |
| `cheatsheet`      | Command cheatsheets and quick-reference one-liners       |
| `snippet`         | Code samples, config fragments, and API examples         |

### CRUD

| Method | Path                          | Purpose                                                              |
| ------ | ----------------------------- | -------------------------------------------------------------------- |
| POST   | `/knowledge/entries`          | Create + index a single entry (sync). `201` on success, `409` on duplicate content. |
| POST   | `/knowledge/entries/batch`    | Bulk create (up to 100 entries). `202`.                              |
| GET    | `/knowledge/entries/{id}`     | Get a single entry by point ID.                                      |
| PUT    | `/knowledge/entries/{id}`     | Update an entry. Smart re-indexing: re-embeds only when `title`, `content`, or `notes` change; metadata-only changes skip embedding. |
| DELETE | `/knowledge/entries/{id}`     | Delete a single entry. `204`.                                        |
| DELETE | `/knowledge/entries`          | Bulk delete by filter. At least one filter required (no accidental wipe). |

`POST /knowledge/entries` body (`CreateEntryRequest`):

```jsonc
{
  "title": "Docker cleanup unused volumes",  // required, max 200 chars
  "content": "docker volume prune -f",       // required
  "content_type": "cheatsheet",              // required, one of the types above
  "language": "bash",                        // optional
  "tags": ["docker", "cleanup", "PROJ-456"], // optional, auto-lowercased
  "source_url": "https://docs.docker.com/...", // optional
  "notes": "Safe to run -- only removes unattached volumes", // optional
  "project": "AgentForge",                   // optional, default "Uncategorized"
  "metadata": { "filename": "cleanup.md" },  // optional, free-form object stored on the point
  "parent_id": "a1b2c3d4-...",               // optional, link this entry as a child of another (attachments)
  "force_unique": false                      // optional, default false; when true, skip content-hash dedup (always create a new point)
}
```

When a `POST /knowledge/entries` hits a content-hash duplicate and the request includes a `parent_id`, the existing entry is reattached under the new parent instead of returning `409`. The response includes `"_reattached": true`.

`PUT /knowledge/entries/{id}` body (`UpdateEntryRequest`): same fields (including `metadata`), all optional.

`DELETE /knowledge/entries` body (`BulkDeleteRequest`):

```jsonc
{
  "tags": ["deprecated"],           // optional
  "content_type": "note",           // optional
  "before": "2026-01-01T00:00:00Z", // optional ISO8601
  "project": "Test"           // optional
}
```

Response: `{ "deleted": 12 }`.

### Search

| Method | Path                       | Purpose                                                    |
| ------ | -------------------------- | ---------------------------------------------------------- |
| POST   | `/knowledge/search`        | Semantic search with optional filters.                     |
| POST   | `/knowledge/search/smart`  | Same as above, with intent metadata (query refinement).    |

Body (`KnowledgeSearchRequest`):

```jsonc
{
  "query": "docker cleanup unused volumes", // required
  "tags": ["kubernetes"],                   // optional, OR-matched
  "content_type": "cheatsheet",             // optional
  "language": null,                         // optional
  "project": "AgentForge",                  // optional, exact match
  "projects": ["mail:a1", "mail:b2"],       // optional, MatchAny (e.g. All Inboxes)
  "limit": 10,                              // optional, default 10, max 50
  "score_threshold": null                   // optional cosine floor
}
```

`project` is a single exact filter. `projects` matches any of the listed project values (used by AgentForge Email for multi-account "All Inboxes"). When both are set, `projects` wins.

Response (`SearchResponse`):

```jsonc
{
  "query": "docker cleanup unused volumes",
  "results": [
    {
      "id": "a1b2c3d4-...",
      "score": 0.94,
      "title": "Docker cleanup unused volumes",
      "content": "docker volume prune -f",
      "content_type": "cheatsheet",
      "language": "bash",
      "tags": ["docker", "cleanup", "proj-456"],
      "source_url": "https://docs.docker.com/...",
      "notes": "Safe to run -- ...",
      "project": "AgentForge",
      "metadata": null,
      "parent_id": null,
      "created_at": "2026-06-20T14:30:00Z"
    }
  ],
  "count": 1
}
```

### Tags & stats

| Method | Path               | Purpose                                       |
| ------ | ------------------ | --------------------------------------------- |
| GET    | `/knowledge/list`  | Slim browse listing: metadata only, no content body (default limit 2000). |
| GET    | `/knowledge/tags`  | Tag faceting: unique tags with counts.         |
| GET    | `/knowledge/stats` | Collection stats: totals, by type, recent, tag count. |

`GET /knowledge/tags` response:

```jsonc
{ "tags": [{ "tag": "docker", "count": 15 }, { "tag": "python", "count": 42 }] }
```

`GET /knowledge/stats` response:

```jsonc
{
  "total_entries": 234,
  "by_content_type": { "snippet": 89, "cheatsheet": 52, "reference": 38, "documentation": 22, "note": 18, "document": 10 },
  "recent_entries": 12,
  "tag_count": 67
}
```

`GET /knowledge/list` response (no `content` field — use `GET /knowledge/entries/{id}` for the body):

```jsonc
{
  "results": [
    {
      "id": "a1b2c3d4-...",
      "title": "Docker cleanup unused volumes",
      "content_type": "cheatsheet",
      "language": "bash",
      "tags": ["docker", "cleanup"],
      "parent_id": null,
      "created_at": "2026-06-20T14:30:00Z",
      "metadata": { "filename": "cleanup.md" }
    }
  ],
  "count": 1
}
```

### Attachment files

Original attachment files (e.g., the PDF that was extracted) can be stored alongside the indexed text. Stored under `knowledge.files_dir` (default `data/knowledge_files`), max size set by `knowledge.max_attachment_bytes` (default 200 MB). Deleting an entry also removes its stored file (*optional).

| Method | Path                                  | Purpose                                                                 |
| ------ | ------------------------------------- | ---------------------------------------------------------------------- |
| HEAD   | `/knowledge/entries/{id}/file`        | Check whether the original file is stored. `200` if yes, `404` if not. |
| GET    | `/knowledge/entries/{id}/file`        | Download the original file. `Content-Disposition` carries the filename. |
| POST   | `/knowledge/entries/{id}/file`        | Upload the original binary for an existing entry. `201`. Merges file metadata into the entry's `metadata` field. |

### Filter, passages & extraction

| Method | Path                                  | Purpose                                                                 |
| ------ | ------------------------------------- | ---------------------------------------------------------------------- |
| POST   | `/knowledge/filter`                   | List entries by metadata filters — no vector search, no query needed.   |
| POST   | `/knowledge/entries/{id}/context`     | Most relevant passages from one entry for a query (page-chunk search).  |
| POST   | `/knowledge/entries/{id}/rechunk`     | Rebuild page chunks for an entry indexed before chunking existed.        |
| POST   | `/knowledge/extract`                  | Extract text from an uploaded file (PDF, text, code, config).           |

`POST /knowledge/filter` body (`FilterRequest`) — every field optional; entries are matched, not ranked:

```jsonc
{
  "content_type": "note",      // optional
  "tags": ["docker"],          // optional, OR-matched
  "project": "AgentForge",     // optional
  "parent_id": "a1b2c3d4-...", // optional — list the children of a parent entry
  "limit": 50                  // optional, default 50, max 200
}
```

Response: `{ "results": [ ...EntryResponse ], "count": N }`.

`POST /knowledge/entries/{id}/context` body (`ContextRequest`): `{ "query": "...", "top_k": 8 }` (`top_k` 1-30, default 8). Returns the best-matching passages plus adjacent pages for context:

```jsonc
{
  "entry_title": "Annual report 2025",
  "total_chunks": 13,
  "passages": [
    {
      "text": "...",
      "score": 0.91,        // 0.0 for adjacent-context pages
      "position": 12,
      "page_number": 12,
      "is_adjacent": false  // true when included only as neighbouring context
    }
  ]
}
```

`POST /knowledge/extract` takes a `multipart/form-data` upload (`file`). Large PDFs (>5 MiB) use `pdftotext` first (faster); smaller PDFs go through pdfplumber with `pdftotext` as fallback. Non-PDF files are decoded as UTF-8. Returns the extracted text plus file metadata:

```jsonc
{
  "text": "...extracted text...",
  "metadata": {
    "filename": "report.pdf",
    "extension": ".pdf",
    "size_bytes": 20480,          // original upload size
    "extracted_bytes": 18200,     // UTF-8 size of extracted text
    "mime_type": "application/pdf",
    "pages": 4                    // PDFs only
  }
}
```

`404` on an unknown entry id (`context`, `rechunk`); `400`/`422` on a missing filename or undecodable/empty upload (`extract`).

## Health

`GET /health`: `{ status, qdrant }`. No auth.

---

# agentforge-web (:8200): agent, chat, memory

The public service: the chat WebSocket, the REST API around it, and every agent runner.

## The agent WebSocket: /ws/chat

This is the primary way to drive the agent. REST can't stream the think -> act -> observe loop.

Connect to `wss://<host>/ws/chat` (optionally `?session_id=<uuid>` to resume, `?source=<client>` to namespace the session).
The client sends a query message. The server streams a sequence of typed JSON events as the run progresses, then a final result + summary.

Client -> server (JSON). The prompt goes in `text`; the mode is chosen from the prompt itself (an `@mode` prefix), so there is no `mode` field:

```jsonc
{ "type": "query", "text": "@agent list the markdown files here",
  "session_id": "...",                     // optional; only used to set the id on the first query
  "overrides": { "provider": "ollama",     // optional; provider is stamped once, on the first query
                 "source": "kb",           // optional; client tag (write-once); default "web"
                 "profiles": {             // optional; per-role model / temperature / max_tokens
                   "agent": { "model": "qwen2.5:32b", "temperature": 0.2 }
                 } } }
{ "type": "cancel" }                       // stop the running job
{ "type": "confirm.response", "request_id": "...", "confirmed": true }
{ "type": "secret.response", "request_id": "...", "value": "..." }  // masked secret (e.g., sudo password)
{ "type": "ping" }                         // heartbeat
```

See [api-examples.md](api-examples.md) for the in-prompt `@mode` / `#source` / `--flag` DSL and runnable `websocat` recipes.

Server -> client: a stream of typed events.
The full set of message types lives in `web/server/protocol.py`. The main families are:

- `session.init` / `session.title`: session lifecycle.
- `agent.routing` / `agent.routed` / `agent.config`: mode + profile selection.
- `tool.call` / `tool.call.revised` / `tool.calls.flush`: tool execution as it happens. `tool.call.revised` replaces a `shell` call with the command that ran after a rewrite. Match it on `match_command`.
- `confirm.request` / `confirm.response`: destructive-action confirmation.
- `secret.request` / `secret.response`: masked secret prompt (e.g., a sudo password). The value is memory-only, doesn't persist, and is never logged.
- `search.meta`: RAG metadata (refined query, filters, scores).
- `prompt.refined`: the opening prompt was rewritten before running (optional; see [modes.md](modes.md#prompt-refinement-optional)).
- `agent.result` / `agent.summary` / `agent.error` / `agent.cancelled`: completion.
- `context.usage`: token-usage estimate after each run.

Every event the client receives is also persisted, so a reconnect can restore the session via the REST endpoints below.

## Sessions & messages

Each chat session row carries a `source` tag (write-once at creation) so external clients can keep their history out of the Agent Chat sidebar. The Agent Chat UI uses `web` (default). Other clients pass `overrides.source` on the first query and/or `?source=` on the WebSocket URL (e.g. `kb` for the Knowledge Base SPA, `felix` / `ask-page` for other frontends). `GET /api/sessions` defaults to `source=web`; pass `source=all` or a specific tag to list others.

| Method | Path                                 | Purpose                                                                |
| ------ | ------------------------------------ | ---------------------------------------------------------------------- |
| GET    | `/api/sessions`                      | List sessions (most recent first). Query: `limit`, `offset`, `source` (default `web`, or `all`). |
| GET    | `/api/sessions/{id}`                 | Session metadata.                                                      |
| GET    | `/api/sessions/{id}/messages`        | Messages (paginated: `limit`, `before`. `limit=0` = all).              |
| GET    | `/api/sessions/{id}/messages/around` | Window around a timestamp. Query: `ts`, `window`.                      |
| GET    | `/api/sessions/{id}/token-usage`     | Real token totals for the session.                                     |
| GET    | `/api/sessions/{id}/job`             | Active worker job for the session, or 404.                             |
| GET    | `/api/debug/sessions/{id}`           | Debug bundle: session row, messages, audit tools, Loki lines (see below). |
| POST   | `/api/sessions/{id}/recap`           | Cumulative running recap (see [Session recap](#session-recap)).        |
| PATCH  | `/api/sessions/{id}`                 | Rename. Body: `{ title }`.                                             |
| DELETE | `/api/sessions/{id}`                 | Delete the session and its messages.                                   |

### Session debug bundle

`GET /api/debug/sessions/{uuid}` returns SQLite session + messages and audit tool rows. Loki log lines are included only when `LOKI_URL` is set (no trailing slash); empty/unset omits logs and sets `logs_error`. Loki is optional and not part of the Compose stack. Helper: `scripts/debug-session.sh <uuid>`.

### Session recap

`POST /api/sessions/{id}/recap` produces a short plain-text running summary for the Web UI (idle timer) or other clients.

Behaviour:

- Only messages **after** the previous recap are read (that recap's `sequence` is the watermark).
- The previous recap text is fed back into the prompt so the result stays **cumulative** while input cost stays proportional to what is new.
- The new recap is stored as a volatile `recap` message (`is_volatile`): it survives reloads but never enters model context or the next recap's message window.
- Generation failures return `created=false` (not an HTTP error) so an idle timer never breaks chat.

Config (`recap.*` / env prefix `RECAP_`):

| Key | Default | Meaning |
| --- | ------- | ------- |
| `enabled` | `true` | `503` when false |
| `profile` | `cloud-light` | Model profile for the summary call |
| `min_new_messages` | `2` | Minimum new summarisable messages (query/result/tool_calls) before regenerating |
| `max_entries` | `60` | Cap on flattened lines sent to the model |

Response (`RecapResponse`):

```jsonc
{
  "recap": "We fixed the login timeout and re-ran pytest.",
  "created": true,
  "sequence": 42,
  "covered": { "from_sequence": 10, "to_sequence": 41, "messages": 8 },
  "reason": null   // when created=false: no_new_messages | too_few | empty_summary | generation_failed
}
```

When there is nothing new enough to summarise, the previous recap is returned with `created=false` and **no LLM call**.

## Memory

Two stores, both populated by the backend after a successful run (not by the caller):

| Method | Path                                 | Purpose                                                              |
| ------ | ------------------------------------ | -------------------------------------------------------------------- |
| GET    | `/api/memory/stats`                  | Fact count + conversation-memory collection stats.                   |
| GET    | `/api/memory/facts`                  | List extracted facts (newest first).                                 |
| DELETE | `/api/memory/facts/{key}`            | Delete one fact.                                                     |
| DELETE | `/api/memory/facts`                  | Clear all facts.                                                     |
| GET    | `/api/memory/exchanges`              | List stored Q&A exchanges (Qdrant scroll). Query: `limit`, `offset`. |
| DELETE | `/api/memory/exchanges/{id}`         | Delete one exchange.                                                 |
| DELETE | `/api/memory/exchanges`              | Clear all exchanges.                                                 |
| GET    | `/api/memory/schemas`                | Cached SQL schemas (for `@sql`). Includes `schema_tool_available`; an import failure returns configured DBs with empty cache metadata instead of 503. |
| POST   | `/api/memory/schemas/{db}/scan`      | Refresh a schema cache.                                              |
| DELETE | `/api/memory/schemas/{db}`           | Clear one cached schema.                                             |
| PUT    | `/api/memory/schemas/cache/disabled` | Toggle "always fetch fresh". Body: `{ disabled }`.                   |

These are **read/manage** endpoints. They don't trigger extraction.
Facts (SQLite `user_facts`) and conversation memory (Qdrant `conversation_memory`) are written automatically after each run **only for FULL-tier modes** (`chat`, `search`/`@qdrant`, `pipeline`) and never in incognito.
Investigative modes (`agent`, `web_search`, `research`, `sql`, ...) keep session chat but skip cross-session memory by policy (`web/server/memory_policy.py`).
So a deployment that has only run `@search`/`@agent` will show empty memory. That's expected.

## Direct tool run

Run a registered tool **without** an agent/LLM loop. Intended for IDE plugins and scripts that need `linter_run`, `test_runner`, docker/git helpers, etc. on the same host PATH as the tools worker.

Routing matches agent cross-dispatch: `tool_routing.yaml` + `AGENTFORGE_DISPATCH_MODE`. In `split` mode the call is enqueued on the role's tools queue (e.g. macOS `agentforge:tools:local`). In `in_process` it runs on the web process registry.

| Method | Path                        | Purpose                                                                 |
| ------ | --------------------------- | ----------------------------------------------------------------------- |
| POST   | `/api/tools/run`            | Execute one allowlisted tool. Body: `tool`, `args`, optional `timeout_s`, `wait`, `session_id`. |
| GET    | `/api/tools/run/{job_id}`   | Poll a job started with `wait: false`.                                  |
| DELETE | `/api/tools/run/{job_id}`   | Cancel a running job (best-effort SAQ abort on the tools worker).       |
| GET    | `/api/tools/run-allowlist`  | List tools allowed for direct run, with resolved role per tool.         |

Default allowlist: `linter_run`, `test_runner`, `k6_load_test`, selected `docker_*` and `git_*`. `shell` / `ssh` are **not** included — open them only via `tools_run.allowed_tools` or `AGENTFORGE_TOOLS_RUN_ALLOW` if you accept the risk. Deny always wins: `AGENTFORGE_TOOLS_RUN_DENY`.

Example (sync wait, local tools worker):

```bash
curl -sS -X POST http://localhost:8200/api/tools/run \
  -H 'Content-Type: application/json' \
  -d '{
    "tool": "linter_run",
    "args": {"path": "/app", "group": "lint"},
    "timeout_s": 300,
    "wait": true
  }'
```

Response fields: `job_id`, `status` (`queued` | `running` | `done` | `error`), `tool`, `role`, `output`, `error`, `duration_s`, `dispatch` (`in_process` | `saq`).

Async: set `wait: false`, then poll `GET /api/tools/run/{job_id}` until `done` or `error`. Job records live in the web process memory (~1h TTL).

See [tools.md — Direct tool-run API](tools.md#direct-tool-run-api) and [local-domains.md](local-domains.md#native-local-worker-optional) for the native worker.

## Trips

Published `@trip` itineraries. JSON is the source of truth under `data/trips/{uuid}.json`. The HTML map is server-templated; the OpenRouteService key stays on the server. Routes are registered **before** the SPA catch-all.

Needs `ORS_API_KEY` or `tools.ors.api_key`. Without a key, the agent tools error and re-route returns 4xx/5xx from ORS.

| Method | Path | Purpose |
| ------ | ---- | ------- |
| GET | `/trips/{uuid}` | Interactive Leaflet map (HTML). `Cache-Control: no-store`. `{uuid}.html` is accepted. |
| GET | `/api/trips/{uuid}` | Trip JSON (hydrated: schedule, geometry). |
| POST | `/api/trips/{uuid}/route` | Re-route. Body: `{ "enabled_stop_ids": ["..."] }`. Origin/destination stay on. |
| PATCH | `/api/trips/{uuid}` | Same as re-route via `enabled_stop_ids`, or replace the trip JSON with `{ "trip": { ... } }`. |

Coordinates in trip JSON and agent tools are `[lat, lon]`. ORS itself uses `[lon, lat]` — the client converts. Optional stops that add more than **+45 min / +50 km** vs origin→destination are disabled on publish; the map can re-enable them.

The WebUI (and any reverse proxy in front of chat) must forward `/trips/` to this service, same as `/api` and `/ws`.

See [modes.md](modes.md) (`@trip`) and [tools.md — OpenRouteService](tools.md#openrouteservice-trips).

## Designs

Pages built by `@design`. One per chat session, stored in the chat database and deleted with the session. Someone else's session answers `404`.

| Method | Path | Purpose |
| ------ | ---- | ------- |
| GET | `/api/design/{session_id}` | `{ "current": page or null, "versions": [...] }`. Versions are newest first, without HTML. |
| GET | `/api/design/{session_id}/versions/{version}` | One version with its HTML. |
| POST | `/api/design/{session_id}/revert` | Body: `{ "version": 2 }`. Copies that version to a new one. `422` when it is already current. |

Each new version sends `{ "type": "design.updated", "version": 3, "title": "..." }` over `/ws/chat`. The web UI passes its component list as `overrides.design_catalogue` with a `@design` prompt.

See [modes.md](modes.md) (`@design`) and [tools.md — Design](tools.md#design).

## Browser runs

Live tests of `@browser`. The runs, their steps and pictures belong to a chat session and are deleted with it. Someone else's session answers `404`.

| Method | Path | Purpose |
| ------ | ---- | ------- |
| GET | `/api/browser/hosts` | `{ "enabled": true, "machines": [...] }`. Machines with a browser that are online. |
| GET | `/api/browser/{session_id}` | `{ "runs": [...], "open": {...} or null, "machines": [...] }`. Runs come with their steps. |
| GET | `/api/browser/{session_id}/pictures/{step_id}` | The picture of a step (JPEG). Checks, failed steps and the last step have one. |
| GET | `/api/browser/{session_id}/log/{what}` | `network` or `console` log of the open page. |
| POST | `/api/browser/{session_id}/stop` | Stop the run and keep the browser open. |
| POST | `/api/browser/{session_id}/close` | Close the browser. |

`/ws/chat` gets `browser.updated` for each step and `browser.result` at the end of a run. A `@browser` prompt can name a machine as `overrides.browser_machine`.

`/ws/browser/{session_id}` is the live view. The server sends JPEG pictures as binary messages, and `state`, `control`, `refused` and `browser.updated` as JSON. Send `{ "type": "next" }` after drawing a picture, or no more will come. `control.take` and `control.release` take and hand back control. While you have it, `{ "type": "input", "kind": "mouse" | "wheel" | "key" | "text", ... }` goes to the page.

A finished run can become a test, or run again:

| Method | Path | Purpose |
| ------ | ---- | ------- |
| POST | `/api/browser/{session_id}/runs/{run_id}/export` | Body: `{ "steps": ["<step id>"], "language": "python" }` (or `javascript`, `typescript`). Returns the test file. |
| POST | `/api/browser/{session_id}/runs/{run_id}/replay` | Runs the chosen steps again ("Try it"). Body: `{ "steps": [...], "passwords": {}, "allowed": [], "go": false }`. |

Both answer `409` with the reason when they cannot.

## Sub-agents

Background runs started by `spawn_agents` (see [tools.md](tools.md#sub-agents)). Someone else's session answers `404`.

| Method | Path | Purpose |
| ------ | ---- | ------- |
| GET | `/api/sub-agents/{session_id}` | The groups of a chat with their runs. |
| POST | `/api/sub-agents/runs/{run_id}/stop` | Stop one sub-agent. |
| POST | `/api/sub-agents/groups/{group_id}/stop` | Stop a whole group. |

## Users, logins and keys

The login of the WebUI, and keys that belong to a user. `AGENTFORGE_ADMIN_USERNAME` and `AGENTFORGE_ADMIN_PASSWORD` set up the admin user.

| Method | Path | Purpose |
| ------ | ---- | ------- |
| POST | `/api/auth/login`, `/api/auth/logout` | Set or revoke the session cookie. Login needs no key. |
| GET | `/api/auth/me` | Who is calling. |
| GET, PUT | `/api/auth/instructions` | The caller's [model instructions](configuration.md#model-instructions). |
| GET, POST | `/api/auth/keys` | List or create keys. The secret is only in the response that creates the key. |
| DELETE | `/api/auth/keys/{key_id}` | Revoke a key. |
| POST | `/api/auth/impersonate`, `/api/auth/impersonate/stop` | Admin: continue as another user, and back. |
| GET, POST | `/api/users` | Admin: list or create users. |
| PATCH, DELETE | `/api/users/{user_id}` | Admin: rename a user, set a password, or delete a user with their chats and keys. |
| POST | `/api/user-data/delete` | Delete your chat sessions, attachments and conversation memory. Body: `{ "confirm": "delete" }`. |

## Film (Simkl link)

OAuth link for the `@film` library's Simkl import (AUTH V2: authorization code + PKCE + client secret).

Needs `SIMKL_CLIENT_ID` / `SIMKL_CLIENT_SECRET` (or `tools.film.simkl_client_id` / `_secret`) and a redirect URI
registered on the Simkl app that matches `tools.film.simkl_redirect_uri` exactly.

| Method | Path | Purpose |
| ------ | ---- | ------- |
| GET | `/api/film/simkl/connect` | Start the link. Returns `{ "authorize_url": "...", "redirect_uri": "..." }` — open the URL in a browser. |
| GET | `/api/film/simkl/callback` | Simkl's redirect target. Exchanges the code for tokens and stores them, then returns a short HTML page. |

The callback is **exempt from the API-key gate** — Simkl redirects the user's browser there and cannot attach a key.
It only completes a login this host started: the `state` must match the pending request and `iss` must be Simkl.
`/api/film/simkl/connect` is *not* exempt, so starting a link still needs a key when `security.api_keys` is set.

Tokens live next to the film database and are stored owner-readable only. A pending login expires after 10 minutes.
Once linked, run `film_simkl_import` (see [tools.md](tools.md#film-library-film)).

## Other REST groups

Grouped by subsystem. See the live `/docs` for full request/response schemas.

| Group      | Prefix                                                                                           | What it covers                                                                                   |
| ---------- | ------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------ |
| Uploads    | `/api/upload*`                                                                                   | Eager multi-file upload per session. Upload limits.                                              |
| Audit      | `/api/audit/*`                                                                                   | Tool/run audit log + stats (Redis streams).                                                      |
| Results    | `/api/results/*`                                                                                 | Session-scoped result cache (Redis, labelled).                                                   |
| Schemas    | `/api/schemas*`                                                                                  | Global DB schema cache (Redis) for `@sql`.                                                       |
| Scheduler  | `/api/scheduler/*`                                                                               | Cron-style recurring agent jobs (APScheduler).                                                   |
| Monitor    | `/api/monitor/*`                                                                                 | Website-change monitors + checks.                                                                |
| Connectors | `/api/connectors/*`                                                                              | Google (Gmail/Drive/BigQuery/YouTube) OAuth + GitLab and GitHub token connections (see [connectors.md](connectors.md)). |
| Permissions | `/api/permissions/commands/*`, `/api/permissions/profiles/*`                                    | Shell/SSH command policy: YAML baseline + SQLite runtime overrides, named profiles (`tight`/`open`/user), dry-run validate (see [SECURITY.md](SECURITY.md#command-permissions-shell--ssh)). |
| Tools run  | `/api/tools/run*`, `/api/tools/run-allowlist`                                                    | Direct allowlisted tool execution (no LLM); SAQ → tools worker or in-process (see [Direct tool run](#direct-tool-run)). |
| Trips      | `/trips/{uuid}`, `/api/trips/{uuid}`, `/api/trips/{uuid}/route`                                  | Published `@trip` maps + JSON + re-route (see [Trips](#trips)). |
| Browser runs | `/api/browser/{session_id}`, `.../pictures/{step_id}`, `.../log/{what}`, `.../stop`, `.../close`, `.../runs/{run_id}/export`, `.../runs/{run_id}/replay` | Live tests of `@browser` (see [Browser runs](#browser-runs)). |
| Designs    | `/api/design/{session_id}`, `.../versions/{version}`, `.../revert`                               | Pages built by `@design` and their versions (see [Designs](#designs)). |
| Film       | `/api/film/simkl/connect`, `/api/film/simkl/callback`                                            | Simkl OAuth link for the `@film` library (see [Film](#film-simkl-link)). |
| Canvas     | `/api/canvas/*`                                                                                  | Per-session pinned-items workspace.                                                              |
| Configs    | `/api/configs*`                                                                                  | Read-only view of whitelisted YAML config files.                                                 |
| Services   | `/api/services*`                                                                                 | Container/service health dashboard + log tail/stream.                                            |
| Catalog    | `/api/catalog/*`, `/api/model-catalog/*`                                                         | Provider/model metadata + cross-provider equivalence (see [model-catalog.md](model-catalog.md)). |
| Misc       | `/api/{welcome,profiles,providers,effort-levels,agents,tools,skills,presets,commands,instructions,dry-run}` | UI-support + config-exposure endpoints. `GET /api/tools` is the runtime tool catalog (name, description, category). |

Many of these exist to back the (separate) chat UI.
The core developer surfaces are search/index (`:8100`), the `/ws/chat` WebSocket, and `/api/memory/*`.

## Internal (LAN-only)

`/internal/*` is a worker bridge (the SAQ workers call back into the web app to read session history, update job status, broadcast events, store snapshots).
It is not part of the public API and is not meant to be reached from outside the Docker network. As defence-in-depth on top of that network isolation, requests must carry the shared `X-Internal-Token` (`AGENTFORGE_INTERNAL_TOKEN`) when it is set! The web service rejects `/internal/*` calls without it. The path is also excluded behind Traefik/NGINX from the public router and being treated as private.
