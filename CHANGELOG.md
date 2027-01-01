# Changelog

All notable changes to AgentForge are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.23.0] - 2027-01-01

### Added

- **`@design`.** Builds one web page per chat from the web UI's Tinker components and changes it with each prompt. Versions are kept and can be restored from the chat or the web UI. Tools `design_get`, `design_save`, `design_edit`, `design_history`, `design_revert`, routes under `/api/design`, migration `012_designs`. To turn it on, copy the `design` entry from `custom_agents.example.yaml` to `custom_agents.yaml`. Needs a web UI that sends its component list
- **`@design` free styling.** A page that declares `data-page-theme="dark"` or `"light"` may use any colour and restyle the components. Needs a web UI that follows the attribute
- **`tool_screenshots`** (custom agents). The model sees the screenshots of the pages it fetches with `web_fetch_rendered`, and a new `@design` chat renders the URL in the prompt first. The `design` example sets `3`. Adds the `pillow` dependency
- `@chat` can draw a picture (SVG) in its reply, for the web UI
- `@design` pages can run their own JavaScript
- `@design` can change Tinker Lab components or make new ones as drafts, shown live on the page. Tools `design_component_save`, `lab_list`, `lab_read`, `lab_import`, `lab_check`, `lab_apply`, migration `013_design_components`. `lab_apply` always waits for your answer, also in a chat set to accept everything. Before writing, Biome, `tsc` and the tests run in a temporary copy of the checkout, and only drafts that add no findings are written. Drafts carry their test file. The tests are model-written code and run with your permissions. Set `design.tinker_lab_path` (`framework-config.yaml`) where the checkout is, and add the tools to the `design` agent
- **`@browser`.** Tests a website in a temporary Chrome on the machine of a local worker, with a live view, takeover, a verdict from the checks, and passwords the model never sees. The model points at elements by number. It uploads a file when the prompt has its full path. A finished run can be downloaded as a test for pytest, JavaScript or TypeScript. Off by default. Tools `browser_*`, routes under `/api/browser`, migration `015_browser_runs`. Setup is in `docs/tools.md`
- **Sub-agents.** `spawn_agents` hands independent parts of an `@agent` or `@search` prompt to background runs, each in its own child chat, and posts one combined reply. Off by default (`sub_agents.enabled` in `framework-config.yaml`). Migration `014_sub_agents`
- **`codex` and `gemini` providers.** They run the Codex CLI and the Antigravity CLI (`agy`) on the local worker, with the account signed in there. Templates are in `profiles/providers/`. `gemini` needs the guard plugin from `agentforge/backends/gemini_guard` and refuses to run without it. Replies are not streamed
- Effort levels work per provider: `codex.yaml` and `gemini.yaml` can have `efforts` and `effort_maps`, like `ollama.yaml`
- **Session notes.** `@memo <note>` saves a note to the Session Canvas and as an instruction for the rest of the session, without a model call. `@agent` can do the same with the `session_note` tool, and "make a note that ..." inside a plain, `@chat` or `@agent` prompt is saved before the rest runs
- **`code_edit`** takes `old_text` and `new_text` to replace an exact passage without a model
- **`system_timeouts:` block** (`config.yaml`) for the wait limits of model calls, shell commands, scheduled commands, monitor checks, `@film` jobs, confirmations and password prompts. `service.run_timeout_seconds` caps a whole run (600 by default)
- `dispatch.tools_worker_concurrency` (`tool_routing.yaml`) sets how many jobs a tools worker runs at once. The file sets 8, a missing key means 4
- `scripts/setup-local-worker.sh` also sets up the worker on Linux, as a systemd user service
- `scripts/deploy-remote.sh` prints how long each step took
- **`tool_output:` block** (`framework-config.yaml`, overridden by `config.yaml`). Caps a tool result per run type: `default`, `agent`, `logs`, `sql`, `custom_agent`. `0` means no cap. Lookup order is `tool_output.<key>`, then `tool_output.default`, then the built-in value. A custom agent's own `max_tool_output` wins. Helpers live in `agentforge/tool_output.py`
- **`limits:` block** (`framework-config.yaml`). The size and count caps that were hardcoded in tool and server code now read from it (`agentforge/limits.py`). `0` or a negative value means no limit. Covers history trimming (`history_turns`, `history_tokens`, `history_*_msg_chars`), file, data, test, CLI, HTTP, git, GitLab, Redis, web fetch, Gmail, Drive and mail bodies, put.io walks, review and builder inputs, scheduler and job output, caches and the result store, audit and classifier logs, Loki lines, memory and fact extraction, and the default context size. Every default equals the previous hardcoded value. Several values are read at import, so a change needs a server restart

### Changed

- **Custom agents and routing.** A prompt without an `@alias` only reaches a custom agent that has `auto_route: true`. Before, every custom agent was offered to the router. Add the key to the agents in your `custom_agents.yaml` that should still be picked. Connector agents stay routable unless set to `false`
- **File writes.** `write_file` and `append_file` no longer ask inside `file_write.auto_accept_paths` (`framework-config.yaml`), which is `/tmp` when the key is missing. Set it to `[]` to be asked every time
- **Admin files.** Signed-in users who are not admins can no longer change `config.yaml`, `.env`, `profiles/`, `plugins/` and the other admin files with the file tools. For shell commands the check is best effort. `security.protected_paths` adds more paths
- The mode classifier is set in `routing.classifier` (`framework-config.yaml`): threshold, hint and profile
- The Docker builds keep installed dependencies when only code changed
- **`@cloud` and custom agents.** `_run_custom_agent` took a fixed 12000-character tool output cap and ignored `agent.max_tool_output`. It now uses `tool_output.custom_agent` (64000 by default), or the agent's own `max_tool_output`. `@cloud` sets `0`. `@logs`, `@sql`, and `@agent` read `tool_output.logs`, `.sql`, and `.agent` (12000, 32000, 64000)
- **`AgentLoop`** takes its default cap from `tool_output.default`. Clipping only runs when the cap is above `0`
- **`putio_list_files`** returns compact JSON without `parent_id` per item. A 169-item folder fits in about a third of the characters. `putio_empty_folder_preview` and `putio_walk_max_items` come from `limits`
- Update locked dependencies (`poetry.lock`)

### Fixed

- **Prompt Lab.** `POST /api/prompt-lab/run` passed each entry of `images` on unchecked, and the Bedrock and Codex providers opened an entry that named a file on the server. The entries are now decoded first, and anything that is not base64 gets a 400
- **Command guard.** `rm` later in a compound command, such as `ls | while read f; do rm "$f"; done`, was treated as safe because only the start of the command was checked
- **`code_edit`.** Nothing is written when the model's answer is cut off
- **Long answers.** An answer that hits the output cap is kept and continued instead of started over
- `@agent` is told to answer when it keeps checking a file after a small fix
- Tool calls that Ollama returns as text (seen with Kimi) are run instead of shown
- **`@cloud`.** Listing a large put.io folder no longer stops after about 50 items with `[... truncated N characters ...]`. The root folder (169 items) now comes back complete at every effort level
- A page written as text is no longer read as calls to tools named after its form fields
- **Custom agents.** `max_tool_output` in `custom_agents.yaml` was dropped while loading, so the agent always got `tool_output.custom_agent`


## [0.22.0] - 2026-12-12

### Changed

- **Iteration caps.** Agent-loop round caps are read from `iterations:` (`framework-config.yaml`, overridden by `config.yaml`). `0` or a missing key means no cap. Every built-in cap is `0`, including `@search`, `@plan`, `@build`, `@review`, `@logs`, `@sql`, `@research` (`research.max_iterations`), connector agents, and the custom-agent fallback. `custom_agents.yaml` sets each agent's `max_iterations` to `0`. `@build` progress events still report the task count

### Fixed

- **`web_fetch_rendered`.** Optional `query` is accepted, same as `web_fetch`. A call that passes `query` no longer fails with an unexpected keyword. Heading sections that mention the text are kept. When none match, or the page has no headings, the article is unchanged
- **Routing.** Suggesting a branch name, commit message, or title from text already in the message stays in `@chat`. "Suggest git branch names from this ticket" is not the command `git branch`, so it does not enter the agent tool loop. "Give me", "write", "generate", and "what would be a good" count as the ask too. A Jira key or a quote marks where the supplied text starts, so words in a ticket title ("edit", "page") are not read as a request. Naming the artifact ("branch names", "commit message", "PR/MR title") is enough without a colon. A short prompt like that after an agent turn no longer stays in `@agent`. A command after the supplied text ("… and create it", "Then push the branch.", "… and apply the change") still goes to the classifier. So does a request for a file, the files, or a patch ("Write a file for each ticket", "Give me the files changed in the ticket", "Generate the patch for the ticket"). A verb inside the ticket title ("ticket Create contact page") does not
- **Routing.** "How do I …", "explain …", and "difference between …" questions are no longer sent to `@agent` by a keyword pair. "How do I delete a remote git branch?" goes to the LLM router with a chat hint instead of skipping it. Questions with a path or about live state ("on this machine", "currently") are routed as before
- **`@discover`.** A synthesis reply that is not valid JSON no longer replaces the report with the parse error. Fences, a preamble, trailing commas, and `True`/`False`/`None` still become a plan. When the reply will not parse, the report shows the playbook output or the command results already collected
- **Routing.** The LLM router returns `needs_tools` with the mode. `needs_tools: false` routes to `@chat` even when the router picked another mode, unless a heuristic pattern already found a non-chat signal. The string `"false"` counts the same as a JSON boolean. `routing.md` decides `needs_tools` first, no longer lists general knowledge under `web_search`, and does not keep a new self-contained request in `@agent` because the previous turn was one

## [0.21.0] - 2026-11-18

### Added

- **SQL tools.** `execute_sql`, `db_query_plan`, `sql_extract_schema`, and `sql_save_schema` ship in the package. They register when `sql_databases` in `config.yaml` has at least one database. `AGENTFORGE_TOOL_PLUGINS` is not required. The `databases` block stays the chunking introspect (`agentforge-chunk-db`). `sql_save_schema(database, path)` writes the schema as Markdown (`<database>-schema.md` when `path` is a directory). See [docs/tools.md](docs/tools.md#optional-sql-tools)
- **Profile `label`.** Optional display name on an AI profile (`label`, or `model_label` as an alias). The provider still receives `model`. A role profile inherits it. `GET /api/profiles` includes `label` (`""` when unset). `GET /api/providers` adds `labels` for abstract profiles that set one; `models` stays the model id. Prompt-lab results include `label`. The config card, the "Calling …" status, fallback badges, and the summary model chain show the label when it is set. A session override that swaps the model id clears the label unless that override sets one

### Changed

- **`@sql`.** The mode uses the `sql` profile (`reasoner`, temperature 0.1, fallback `agent-light`) instead of `cloud-heavy`. The loop has no iteration cap. Duplicate-call guards, error escalation, and cancel still stop a runaway. The tool list is `sql_extract_schema`, `sql_save_schema`, `execute_sql`, `read_file`, and `write_file`. A request to save the schema calls `sql_save_schema` only. `GET /api/memory/schemas` still returns configured databases with empty cache metadata when the schema module cannot be imported. Scan, clear, and the cache toggle return 503 with `sql_schema_tool could not be imported` in that case

### Fixed

- **Swagger.** `/docs`, `/redoc`, and `/openapi.json` are outside the API-key gate on the API and the web app. Authorize accepts `Authorization: Bearer <key>` or `x-api-key`. Try it out still hits the gate. Every other route stays closed

## [0.20.0] - 2026-11-14

### Added

- **`action`**: one named argv template, run with `shell=False`. The model passes `name` and slot values in `args`. Built-ins are `file-size` (`stat -f %z` on macOS, `stat -c %s` on Linux), `file-bytes`, `git-status`, and `git-log` (`n` from 1 to 50, default 20). `tools.actions.allow` replaces that list. A `darwin` or `linux` argv wins over `argv` on that OS. `tools.actions.timeout` defaults to 30 seconds. A custom agent only sees it when `tools:` names `action`. The built-in `@agent` list does not include it. See [docs/tools.md](docs/tools.md#actions)
- **Shell host in the prompt.** Each worker publishes `get_system_context()` to Redis `agentforge:host-context:{role}` at startup. In split mode the agent prompt is rendered per run from the worker that runs `shell`, so a Linux web container does not describe itself as that machine. A missing publish says the OS is unknown and points at `wc -c`. Darwin's short summary keeps `stat -f '%z'` and `sed -i ''`
- **`tool.call.revised`.** When `shell` changes the command before it runs (GNU `stat -c %s`, `rm` flags, the platform rewrite, an iCloud path, auto-sudo), the event carries the command that ran and the stored tool call is updated. Parallel plans do the same. `POST /api/tools/run` still returns the output text only

### Changed

- **Routing.** The classifier sees the instruction. A paste under a blank line is not included, so "cron job" or "run" inside that paste does not pick `@scheduler` or `@agent`. One mode regex is medium confidence, and the routing model may disagree. Reformatting, rewriting, or translating text already in the message stays in chat. A request for markdown links from two or more pasted paths is answered in the server (`path-links`, no model, no tools)
- A session with `source=afemail` stays on `@afemail` when the message has no mode prefix. An explicit `@search`, `@agent`, or another custom alias still wins. A leading `@` that matches nothing still returns the unknown-prefix error
- **`web_fetch(url, query="")`.** `query` asks for the sections that match. Tavily returns those chunks joined with `[...]`. Omit it for the whole page. A failed fetch is not tried on the next provider, and that URL is served from a short failure cache. HTML becomes article markdown (nav, footer, and scripts dropped). A cap cuts on a heading or a blank line. `web_fetch_rendered` asks the sidecar for article HTML (`layout=true`) and uses the same cleanup. Monitor diffs still hash the collapsed body. The example `fetch_max_chars` is 1000000
- **`@research`.** `research.max_tokens` caps `num_predict` for that run (code default 131072) on a copy of the profile, so other callers of the same profile are unchanged. `research.max_tool_output` still defaults to 5000 when the key is absent. `0` or a negative value falls back to 5000. The example sets 12000. Page-tool output clips on a heading. Other tools keep the old truncation note. The sub-agent prompt tells the model to pass `query` on `web_fetch` and not to ask for a larger fetch
- The web image installs `libatomic1` before Playwright's Firefox driver. The driver has to start before `playwright install-deps` can pull that library

### Fixed

- On Darwin, `shell` rewrites GNU `stat -c %s` and `--format=%s` to `stat -f '%z'` before the command runs. Other `stat` formats are left alone. `stat` no longer goes through the platform-rewrite model
- Worker live events (`tool.call` and the rest of the broadcast set) use an async httpx request hook. `AsyncClient` drops a sync hook, so those posts never left the worker. A non-2xx broadcast is logged with the status code

## [0.19.0] - 2026-11-06

### Fixed

- **Model instructions.** `user_context.md` (`user_context` in `config.yaml`) is the admin user's text. The home greeting and the system prompt read it for the admin and when there is no caller, on each request. A `Name:` line supplies the first name. Another user gets the `instructions` column on their row (`GET`/`PUT /api/auth/instructions`). Empty text sends no personal block and the greeting has no first name. A save does not write the file, and the admin row's column is ignored. While impersonating, the target's text is the one that is used. Migration `009_user_instructions`
- `GET /api/sessions/{id}` logs `missing` or `denied` when that chat is gone or belongs to someone else. The 404 body stays `Session not found` either way
- API timestamps from the chat database include the server's local offset. The columns stay naive. Sessions, messages, facts, instructions, notes, scheduled jobs, monitors, connections, users, API keys, prompt-lab runs, Botty session search, and canvas reads all use `_iso`. A browser on CET was reading the UTC container clock as local time, so a finished follow-up looked about an hour old and the chat poller left "Agent is working..." up. OAuth token expiry stays naive, and job-store times were already UTC
- `@film` library membership, status, ratings, and named lists belong to the signed-in user. `film_lists` and the other `film_list_*` tools, plus library search, stats, and status, only see that user's rows. Existing rows stay with the admin user. With no caller, nothing is filtered. Title metadata (`media`, `episodes`) stays shared. The film Qdrant collection (`tools.film.collection`) stores `user_id`. Existing points stay with the admin user and keep the TMDB id. Search, count, and later upserts only see that user's points. Another user gets a separate point and does not overwrite the admin point. Simkl tokens are per user; a token already on disk stays with the admin, and another user does not inherit `SIMKL_ACCESS_TOKEN`

## [0.18.0] - 2026-11-05

### Added

- **Users.** Migration `006_users` adds `users`, `api_keys`, and `auth_sessions`, plus `user_id` on `chat_sessions`, `command_notes`, `user_facts`, and `session_instructions`. Existing rows backfill onto the admin user. `user_facts` is unique on `(user_id, key)`. Messages and canvas items have no owner column of their own; reads go through the parent session
- **Login and keys.** `POST /api/auth/login` checks a username and password and sets an HttpOnly cookie `af_session` (about 30 days, `SameSite=Lax`, no `Domain`). It does not mint an API key. `GET /api/auth/me` and `POST /api/auth/logout`. Per-user keys are `GET`/`POST /api/auth/keys` and `DELETE /api/auth/keys/{id}`: the hash and a prefix are stored, the secret is returned once. Admin user routes are `GET`/`POST /api/users`, `PATCH /api/users/{id}` (username and password), and `DELETE /api/users/{id}`. Delete removes that user's chats, keys, login sessions, uploads, conversation-memory points, and personal knowledge points. The admin row cannot be edited or deleted here. Its name and password stay on the environment variables. The admin row id is `00000000-0000-0000-0000-000000000001`. `AGENTFORGE_ADMIN_USERNAME` sets the login name at startup (default `admin`; 2-32 characters: a letter, then letters, digits, `_` or `-`). There is no email. `AGENTFORGE_ADMIN_PASSWORD` sets that password at startup. `deploy.env` forwards the username and password into the app containers. The WebUI wall is on when that password is set. Script keys stay in `config.yaml` `security.api_keys` and authenticate as that same admin user. A blank `AGENTFORGE_API_KEYS` does not clear the yaml list. Those keys are not copied into SQLite
- A resolved user only sees their own sessions, bookmarks, facts, instructions, canvas, uploads, and recalled conversation memory. `is_admin` can create users and can create a key for another user. That key is stamped with the target user and does not open anyone else's chats. With neither script keys nor an admin password set, auth stays off and the owner filter stays unset, so a local install behaves as before
- Personal Qdrant collections store `user_id`. Search, list, get, delete, stats, `kb_search`, and the `qdrant` tool only return that caller's points in `knowledge_entries`, `kb_note_entries`, `kb_mail_entries`, `snippet_entries`, and `conversation_memory`. Points that have no `user_id` are stamped with the admin user the next time that process opens the collection. The macOS apps keep using the admin key, so they keep those points. Another user's key does not. The indexed document collection (`qdrant.collection_name`, what `@qdrant` searches) stays shared. Auth off does not filter
- Connections, cached DB schemas, scheduled jobs, and website monitors are per user. Migration `007_user_resources` adds `user_id` on `connections`, `scheduled_jobs`, and `monitor_jobs`. Existing rows stay with the admin user. A schema cache written before this build is adopted by that user on read. Another user does not see those linked accounts, and connector tools refuse their tokens. Command policy, the indexed document collection, model profiles, and prompt-lab history stay shared. Configured SQL database names still come from `config.yaml`
- **Impersonation.** An admin browser session can `POST /api/auth/impersonate` with another user's id. That revokes the admin cookie and sets a new `af_session` for that user. Migration `008_impersonation` adds nullable `auth_sessions.impersonator_user_id`. `GET /api/auth/me` includes `impersonator` while that session is active. `POST /api/auth/impersonate/stop` revokes it and sets a new admin cookie. The admin id is read from the row. Logout revokes the current cookie and does not return to the admin. An API key cannot start or stop this. The admin row cannot be impersonated, and an impersonation session cannot start another one
- SAQ jobs carry the user who enqueued them and send `X-AgentForge-User` on worker callbacks. Internal session routes reject a session owned by someone else. The internal token is still not a person. Jobs already queued before this build have no user id; once auth is on, their internal session writes 404 until they carry that header
- The agent loop names the model call in flight. `agent.thinking` carries `model`, `profile`, `provider`, `messages`, and `purpose` (`final` when the loop forces a closing answer with tools off). A fallback hop emits `agent.model_fallback` before the call returns, and that event is persisted
- `pipeline.step` (running only) before profile selection, parallel planning, parallel synthesis, the `@coding` planner and parameter extractor, and opening-prompt refinement. Chat's `agent.progress` text includes the model
- `@review` specialists stream `review.progress` phases `model`, `tool`, and `fallback`. The `starting` payload includes each specialist's model
- Worker broadcasts now include `agent.progress`, `pipeline.step`, and `parallel.group`. `agent.model_fallback` stays off that list so a persisted hop is delivered once

### Changed

- A second `query` on `/ws/chat` (a follow-up, Run now, or `query.reroute`) waits until the in-flight turn's `agent.cancelled` card is stored before the new prompt is classified. Inline runs are cancelled and awaited. Worker wait-tasks stay up: the job is marked cancelled, and a later worker `done` or `running` does not overwrite that, so the waiter does not send `run.idle` into the next turn. If no card shows up in time, one is written and a later worker copy for those job ids is dropped. A leftover job row with no live task is cancelled and suppressed without a card
- `#remember` and `#forget` send `run.idle` when they return, so a client that queues the next prompt is not left waiting. `instruction.cleared` still does not end a turn by itself

### Fixed

- Live `tool.call`, `tool.calls.flush`, and confirm events stay on the run that is executing the tool. The shared registry handler used to close over whichever run called `setup_registry` last, so a second session in flight received the first session's live tool calls. Pool threads (research, review, parallel tool calls, discover, `@build`) keep that binding. The stored transcript was already per session

## [0.17.0] - 2026-10-24

### Added

- **`decide` / `POST /v1/systemone`**: Clef is a decision call, not chat. The Ollama server needs **0.40.6** or later for `clef:cloud`. The route exists from 0.35.0; an older server returns `404 page not found` and Clef never runs
- **`@film`** (aliases `@movie`, `@movies`): TMDB lookup plus a local `film_db` SQLite library and named lists (`film_lists`, `film_list_create` / `_show` / `_add` / `_remove` / `_delete`). Qdrant uses `media_fingerprints`. Simkl AUTH V2: `GET /api/film/simkl/connect` then `film_simkl_import`
- **`web_fetch_scrapling`**: GETs one http(s) URL through Scrapling's `Fetcher` (curl_cffi, Chrome TLS impersonation) and returns cleaned markdown. No JavaScript, no browser — `web_fetch_rendered` is still the SPA path. Optional `selector`, `max_chars` capped at 64k. Needs the `scrapling[rag]` extra; without it the tool registers and errors at call time
- **Plan directories for `@plan` / `@build`**: a plan is now `~/agent-forge/plans/<slug>-<stamp>/` (`plan.md`, one `task-N-brief.md` per task, `progress.md`). Workers write `task-N-report.md`, Python owns `progress.md`, and a later `@build` skips tasks already `complete`. A blocked task stops the run; `@build` again retries it. Apply bundle is `apply.json.gz` inside the directory. Single-file `*.md` plans from 0.16.0 still run as before
- **Parent/child sessions**: `POST /api/sessions` creates a session row directly and takes an optional `parent_id`. Children stay out of the default listing — `GET /api/sessions?parent_id=<id>` lists one task's calls. `parent_session_id` is write-once and deleting a parent removes its children. Migration `005_session_parent`
- **`image_analyze`**: describe a local screenshot or image with the `vision` profile. Raster formats only (png / jpg / webp / gif / bmp / tiff), 20 MB cap. A path written in the prompt is not attached on its own — the tool reads the file on the machine that owns it. `read_file` on an image returns binary, not a description
- TMDB `tv_season`, `tv_episode`, and `watch_providers`: one season's episodes, one episode's detail, and stream / rent / buy availability per region (JustWatch via TMDB)
- Two Ollama Cloud prompt-lab scripts under `sandbox/scripts/` — a one-shot prompt sweep and a code-edit sweep across profiles. Both are paid: every profile hits Ollama Cloud
- **Tool allowlist enforced in the registry**: `ToolRegistry.execute(..., allowed_tools=[...])` and `deny_if_not_allowed()` refuse any name outside a mode's or custom agent's list before the tool runs, instead of trusting the prompt. `None` means unrestricted. Checked on every dispatch path (in-process, same-role, cross-role, SAQ worker)

### Changed

- **Web-search providers are configured per provider.** Each gets its own block with `enabled` / `api_key` / `max_results` / `fetch_max_chars` (`tools.web_search.ollama.*`, `.brave.*`, `.tavily.*`). A disabled provider is dropped from the chain even when `provider_fallbacks` lists it. The old root-level `api_key` / `max_results` / `fetch_max_chars` still work as a fallback (a provider block wins; using the legacy root logs one warning), so existing configs keep running
- **Rate-limited providers cool down instead of being retried.** A `RateLimitError` sets `websearch:cooldown:<provider>` in Redis and the chain moves to the next provider; a plan-limit cooldown runs until the first of the next month, a `429` honours `Retry-After`, anything else is 60s. Shared by the web containers and the native worker. Redis being down fails open
- `search_with_fallback(query, max_results)` takes `max_results=0` to mean "each provider uses its own configured `max_results`". A caller that passed `0` before got no results; it now gets the configured count
- `agentforge.__version__` is read from the installed distribution metadata instead of being a hand-maintained constant (it had been stuck at `0.13.0`). Outbound user-agents derive from it
- **`@research` reads a `research:` config block** instead of hardcoded constants: `max_workers`, `max_iterations`, `max_tool_calls`, `max_tool_output`, `min_sub_agents` / `max_sub_agents` (were a fixed 3-8), `planner_profile`, `aggregator_profile`, and per-complexity `profiles.simple` / `.medium` / `.complex`. Defaults match the previous values, so an existing config behaves as before
- `AGENTFORGE_DISPATCH_MODE` defaults to `split` for the SAQ tools worker in `docker-compose.yml` and `docker-compose.remote.yml`, so a pinned `@film` / `@coding` job still dispatches `write_file` to the Mac worker instead of writing inside the container

### Fixed

- **`shell` no longer loses output on timeout or cancel.** Reading both pipes only after the process exited deadlocked once the OS pipe buffer filled (~16–64KB): the child blocked in `print`/flush, `poll()` never returned, and the timeout then discarded everything it had written. Reader threads now drain stdout/stderr from the start, and a timed-out or cancelled command returns the output captured so far
- Simkl OAuth tokens and the PKCE verifier are stored owner-readable only, and a pending login expires after 10 minutes rather than staying valid indefinitely
- Both OAuth redirect targets (`/api/connectors/auth/callback`, `/api/film/simkl/callback`) are exempt from the API-key gate — the provider sends the user's browser there with no key, so `security.api_keys` used to 401 the whole flow
- Both OAuth callbacks report a failure generically and keep the detail in the server log — a token-exchange error message can carry the provider's whole response
- `file.diff` events no longer arrive twice in split mode. The worker's event callback already broadcasts, so the extra live send duplicated every diff card; the in-process database still needs it and still gets it
- The last-resort web-search escalation in the agent loop honours the mode allowlist like every other tool call
- `GET /api/health` is exempt from the API-key gate, as [docs/SECURITY.md](docs/SECURITY.md) always claimed. Only `/health` was, so `deploy-remote.sh` reported the web tier as down on any deployment with `security.api_keys` set. Covered by `tests/test_auth_exempt_paths.py`
- `framework-config.example.yaml` documents the `research:` block, `coding.allowed_roots` / `coding.snapshot_ttl_seconds`, and `tools.film.simkl_access_token` — every key the code reads now has an example entry, and the two `coding` defaults shown match the code
- [docs/tools.md](docs/tools.md) covers `web_fetch_scrapling`, `image_analyze`, `decide`, the `film_*` tools, and the new TMDB lookups; [docs/api.md](docs/api.md) covers the Simkl OAuth endpoints

### Removed

- Nine unused helpers that nothing called: `is_tmdb_available()` and its cached probe state, `abort_agent_job()`, `_check_already_done_http()`, `_send_secret_redaction_warning()`, `_ctx_tokens()`, `_image_optimize_quality()`, `_image_strip_metadata()`, and the `_set_*_provider_for_test` seams

## [0.16.0] - 2026-09-13

### Added

- **`@plan` / `@build`**: investigate a repo, write a markdown plan under `~/agent-forge/plans/`, wait for Approve / Keep drafting, then run queued workers. Plan is read-only. Build writes in place (`write_file unique=false`). Pin to the `local` worker in split mode. See [docs/modes.md](docs/modes.md)
- Build apply bundle next to the plan (`*.apply.json.gz`): **undo the build** restores pre-build files; **apply the changes again** / `@build redo` writes the recorded bytes back without an LLM
- **`@review`** styles: `single` (default, one large-context reviewer), `deep` (specialists + merge), `classic`. Read-only (no `write_file` / `code_edit`). Report written to disk with a timestamped name. Apply-from-review is `@agent`, not `@coding` or `@review`
- Session debug bundle: `GET /api/debug/sessions/{uuid}` (SQLite + audit; optional Loki when `LOKI_URL` is set). Script: `scripts/debug-session.sh`
- Plan-approval confirm `kind=plan`: ignores Yes-all / session auto-accept; UI shows Approve / Keep drafting
- `file.diff` write/edit receipts (`action=written|edited` + `post_hash`) after a successful confirm
- Session title generation and token totals for `@plan` / `@build` / `@review`

### Changed

- Ollama `extra_body` only forwards keys `Client.chat()` accepts. `reasoning_effort: max` / `think: "max"` map to `think: "high"` (the Python client rejects `max` and unknown kwargs, which used to fall coder over to heavy)
- Agent summary tool map counts real calls, not `{name: 1}`
- Confirm broker fail-closed on timeout (deny, not fail-open)

### Fixed

- Plan confirm no longer auto-starts `@build` from leftover Yes-all
- Tool calls persist from `ctx.metadata["agent_iterations"]` (AgentLoop has no `_iterations`)
- Write-file unique remapping of occupied parents (`foo` → `foo_1/`) skipped for plan/build in-place writes

## [0.15.0] - 2026-08-23

### Added

- **`@trip` / `@tripplanner` custom agent**: plans A→B drives or city walking tours with timed stops, then publishes an interactive Leaflet map. OpenRouteService for geocode / directions / POIs (`ORS_API_KEY` or `tools.ors.api_key`). Map at `GET /trips/{uuid}`; toggling a stop re-routes via `POST /api/trips/{uuid}/route` (the key never reaches the browser). Optional detours over +45 min / +50 km vs origin→destination are disabled on publish. See [docs/modes.md](docs/modes.md), [docs/tools.md](docs/tools.md#openrouteservice-trips), [docs/api.md](docs/api.md#trips)
- OpenRouteService + trip tools: `ors_geocode`, `ors_reverse`, `ors_route`, `ors_pois`, `trip_publish`, `trip_get`, `wiki_place_image` (Wikipedia REST thumbnail; never invent image URLs). Routed `remote` in `tool_routing.yaml`
- Trip JSON store under `data/trips` (`AGENTFORGE_TRIPS_DIR` override). FastAPI trip routes registered before the SPA catch-all
- Session profile overrides: Web UI `overrides.profiles[<role>]` (`model` / `temperature` / `max_tokens`) applied in `AIClient` for agent, chat, custom-agent, search, logs, SQL, discovery, coding, scheduler, and monitor
- Fence-aware `<think>` stripping (`agentforge/backends/_thinking.py`) so quoted tags inside fenced/inline code survive. Ollama native `message.thinking` is read instead of dropped
- Agent loop: empty-content / native-thinking nudge, plan-fragment detection after tools, salvage leftover thinking only after a nudge. Backends no longer promote thinking as the final answer (that cut multi-step runs short)
- `agent.summary` `models` chain filled from the runner's `AIClient` (not only the request-scoped contextvar)
- `GET /api/memory/schemas` returns `schema_tool_available` and never 503s when the private SQL plugin is missing
- Compose: `ORS_API_KEY`; bind-mount `markdown/local` and `plugins/`; `deploy-remote.sh` copies those overlays on `--config-only`
- Tests: trip service/API/ORS tools, session overrides, Ollama thinking, inline `<think>` strip, models-used

### Changed

- `mail_api_tools` is private: `plugins.mail_api_tools:register_mail_api_tools` via `AGENTFORGE_TOOL_PLUGINS`. Public `agentforge.tools.mail_api_tools` raises `ImportError`
- `.dockerignore` excludes private overlays (`custom_agents.yaml`, `tool_routing.local.yaml`, `deploy.local.env`, …) and the `scripts/` tree; `plugins/` is still COPY'd so private plugins bake on a private build host
- `Dockerfile.web` creates `/app/data/trips`
- Agent prompt: put the full answer in response content, not only in a private thinking channel; copy tool-result code verbatim

### Fixed

- Naive `<think>` regex no longer destroys quoted examples inside fenced/inline code
- Memory schemas endpoints 503'd the whole Memory modal when `sql_schema_tool` was absent
- Custom-agent / search / logs summaries omitted the models chain

## [0.14.0] - 2026-07-30

### Added

- **Direct tool-run API** for IDE clients (no LLM loop): `POST /api/tools/run`, `GET /api/tools/run/{job_id}`, `DELETE /api/tools/run/{job_id}` (cancel + SAQ abort), `GET /api/tools/run-allowlist`. Allowlisted tools (`linter_run`, `test_runner`, docker/git helpers, …) route via `tool_routing.yaml` to the native tools worker (SAQ) or run in-process. Config `tools_run.allowed_tools` plus `AGENTFORGE_TOOLS_RUN_ALLOW` / `AGENTFORGE_TOOLS_RUN_DENY`. See [docs/api.md](docs/api.md#direct-tool-run) and [docs/tools.md](docs/tools.md#direct-tool-run-api)
- **Playbooks**: curated command-combinations + Jinja2 output templates for `@discover`. Registry `playbooks.yaml` + templates under `markdown/playbooks/*.jinja`, retrieved semantically from a dedicated Qdrant collection (`agentforge_playbooks`, threshold-gated). A match seeds the investigation's probe commands and replaces LLM scoping (single pass, `skip_analysis`), and the rendered template pre-structures the synthesis input. Per-playbook `synthesis: diagnostic|informational` picks the cleanup-plan or descriptive-report prompt. CLI: `python -m agentforge.playbooks.cli reindex|list|match`. Config under `playbooks.*`
- **Recap**: `POST /api/sessions/{id}/recap` returns a cumulative running summary of a session. Only messages after the previous recap are read (its `sequence` is the watermark) and the previous recap text seeds the prompt, so the summary covers the whole session at incremental cost. Persisted as a volatile `recap` message so it survives reloads without entering model context. Idle-safe: fewer than `recap.min_new_messages` (default **2**) or no new messages returns the previous recap with no LLM call. Config under `recap.*`
- **`@rebase` skill** (`markdown/skills/git-rebase.md`): drives the local rebase-onto-default-branch flow, proposes per-file conflict resolutions and waits for approval, and enforces `--force-with-lease` (never bare `--force`, never the default branch)
- **AgentForge Email** knowledge collection: `knowledge.mail_collection_name` (`kb_mail_entries`), allowed via `X-Knowledge-Collection` / session `source=mail`. Search accepts `projects: [...]` (MatchAny) for multi-account All Inboxes filtering
- **JetBrains / IntelliJ custom-agent prompt** (`markdown/custom-agents/intellij.md`) for IDE-context agent runs

### Changed

- Session compaction and recap share one conversation flattener (`web/server/summarise.py`) instead of each carrying its own copy
- `Dockerfile.web` ships `playbooks.yaml` alongside `skills.yaml`
- New dependency: `jinja2` (playbook templates)
- **`linter_run`**: multi-tool quality groups (ruff/flake8, black/isort checks, …); `tool_name=black|isort|flake8|mypy|…` resolves via a built-in known-tool map when missing from config; improved `--fix` for black/isort
- **Secret redaction**: high-entropy catch-all defaults **off** (fewer CamelCase false positives); skip pure CamelCase / snake_case identifiers when HE is on; clearer `SECRET_REDACTION_ENABLED` force on/off; compose + native tools-worker launchd plist default redaction **off** for whole-file coding paths
- `deploy-remote.sh` health probes: retry loop, web checks `/api/health` (not `/`), correct compose container name prefix, non-fatal SSH/health failures so the Done banner still prints

### Fixed

- **Command policy store no longer migrates on the shell/SSH hot path.** Opening the chat DB ran `create_tables()` (a full Alembic upgrade) on every command, which serialised each one behind a SQLite write-lock upgrade (`journal_mode=DELETE`) and deadlocked when the native worker and the web container share `web_chat.db`. A genuinely missing table is now repaired lazily by `get_runtime_override`; YAML policy stays authoritative either way
- **`@discover` no longer double-persists `discovery.plan`** (plan widget rendered twice on session reload)

## [0.13.0] - 2026-07-19

### Added

- **Command permission profiles** (Claude/Grok-style presets): `tools.command_permission_profiles` in config (builtins `tight`, `open`) plus user-saved SQLite profiles. REST under `/api/permissions/profiles` (list, get, apply, put, delete). Synthetic apply ids: `__yaml__` (clear overrides → config only), `__blank__` (empty lists). Migration `004_perm_profiles`. See [docs/SECURITY.md](docs/SECURITY.md)
- Migration **`003_command_policy`**: ensure `command_policy_overrides` exists on DBs already at head without the table
- `agent.tool_exec` **done** events include truncated `output` preview (≤1500 chars) for live clients (Felix `-vv`, Web UI)
- Worker-mode **broadcast** forwards `agent.tool_exec` / `agent.iteration` / `agent.thinking` (previously only `tool.call` / `tool.calls.flush` reached live clients in split mode)
- Dry-run **tools** step for `custom:*` modes uses the custom agent’s declared tool list (not the full profile catalog)
- Docker Compose **bind-mounts** `custom_agents.yaml` and `custom_agents.local.yaml` so private agents (e.g. `@felix`) load on remote deploys
- `deploy-remote.sh` seeds missing custom-agent YAML placeholders and syncs `custom_agents.local.yaml` on config-only deploys
- Read-only gate: pure version/help probes (`npm --version`, `node -v`, …) and bare `version`/`help` subcommands allowed under `read_only` runs

### Changed

- Command policy store uses the chat DB (`web.database_path`, default `data/web_chat.db`)
- Runtime override merge is a **full document** (empty lists clear YAML baseline; no silent fall-through)
- `config.example.yaml` documents permission profiles and uses `data/web_chat.db` as the chat DB example

### Fixed

- Felix/Web clients not receiving tool result previews on SAQ worker runs

## [0.12.0] - 2026-07-18

### Added

- **Command permissions** for `shell` / `ssh`: segment-aware allowlist, denylist, and confirm modes (`tools.*.permissions` in config). YAML baseline plus runtime overrides (SQLite), enforced **before** CommandGuard / user confirm. REST API under `/api/permissions/commands/*` (get/put overrides, dry-run validate with optional draft policy). See [docs/SECURITY.md](docs/SECURITY.md)
- **Alembic migrations** for SQLite: chat DB (sessions, tools, monitor, connectors, **canvas**) and **prompt_lab** DB. Auto-upgrade on web boot; Docker `agentforge-web` entrypoint runs `upgrade-all` before uvicorn/SAQ. Legacy DBs are stamped (no re-CREATE). Applied history in `schema_migrations` (`revision`, **filename**, `applied_at`). CLI: `python -m web.server.database.cli upgrade-all|upgrade|current|applied|history|revision`. See [docs/architecture.md](docs/architecture.md#sqlite-schema-alembic)
- CI **Type Check (ty)** job: [Astral `ty`](https://docs.astral.sh/ty/) (Rust-based, pairs with Ruff) on `agentforge`, `chunking`, `sidecar`, `sandbox`, `tests`
- `[tool.ty]` configuration in `pyproject.toml` with `app/` and `web/` excluded until diagnostics are cleared; `ty` added to the `dev` extra
- `alembic` dependency and console entry point `agentforge-db`

### Changed

- **Dependencies simplified to production + dev only**: all runtime packages (framework, chunking CLIs, and the full headless service stack) live in `[project.dependencies]`; `[project.optional-dependencies]` now has only `dev` (ruff, ty, pytest). Removed granular extras (`bedrock`, `browser`, `service`, `all`, …)
- CI runs on **pull requests only** (removed `push` to `master`) so merge does not duplicate the same lint/build/typecheck pass and added `concurrency` to cancel stale PR runs
- Cleared all `ty` diagnostics in `agentforge/` (138 → 0): `chat()` overloads, tool registry typing, Playwright wait literals, config coercion helpers, and assorted narrowings
- `ChatDatabase.create_tables()` / Canvas / Prompt Lab schema setup use Alembic instead of ad-hoc `create_all` + `ALTER TABLE` blocks
- Shell `allowed_commands` / `blocked_patterns` still work as legacy keys under `tools.shell` when `permissions.*` lists are empty

### Removed

- Hand-written SQLite column migrations inside `web/server/database/manager.py` (replaced by Alembic revisions)

## [0.11.0] - 2026-06-28

### Added

- Apple Reminders agent tools (`reminders_status`, `reminders_lists`, `reminders_show`, `reminders_add`, `reminders_edit`, `reminders_complete`, `reminders_delete`) in `agentforge/tools/reminders_tools.py`
- `remindctl` backend (`brew install steipete/tap/remindctl`) with `osascript` / AppleScript fallback when `remindctl` is absent
- Split-deploy support: reminders tools register on every worker so remote agents pass `has_tool()` and cross-dispatch to the Mac `local` worker. Execution uses EventKit on Darwin only
- Server-side due-date normalization (`tomorrow`, `today`, `tomorrow 09:00`) and rejection of past absolute ISO dates
- Title-to-ID resolution for `reminders_delete` and `reminders_complete` (exact title match against open reminders)
- Agent prompt rule and per-turn reminder-query suffix in `_run_agent` to steer models toward `reminders_*` tools

## [0.10.0] - 2026-06-27

See git history for earlier releases.
