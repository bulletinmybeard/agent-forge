# Modes

Every prompt runs in a mode. You pick one with an `@prefix` at the start of the message (see [api-examples.md](api-examples.md) for how to send it). Without a prefix the server classifies the message. It classifies the instruction, not a note, list, or log pasted under a blank line, so words in that paste do not pick the mode. A request to reformat, rewrite, or translate text already in the message stays in chat. Asking for markdown links from two or more pasted paths is answered in the server (`path-links`) and does not call a model. Mentioning an existing cron job does not select `@scheduler`. RAG prefixes (`@qdrant` and its aliases `@docs` / `@find`) can appear anywhere in the prompt; the rest must lead.

Modes also read the in-prompt `#source` filters and `--flags` documented in [api-examples.md](api-examples.md#specify-the-mode-sources-and-flags-per-prompt).

Files uploaded with a prompt (via `/api/upload/{session_id}`) are injected as context for the run. Images go to the model's vision input and text documents are appended to the message. This works in plain chat, `@agent`, and the worker modes (`@search`, `@logs`, `@sql`, `@discover`, `@pipeline`, `@review`, `@research`, `@coding`, `@plan`, `@build`).

## Built-in modes

| Prefix                | Mode       | What it does                                                                                             |
| --------------------- | ---------- | -------------------------------------------------------------------------------------------------------- |
| `@chat`               | chat       | General LLM knowledge. No vector search, no tools. For indexed data use `@qdrant`.                         |
| `@qdrant`             | search     | RAG over your indexed data in Qdrant. `#source` tags filter by source. Can appear anywhere.              |
| `@docs`, `@find`      | search     | Aliases for `@qdrant` (same mode; kept for older prompts and docs).                                      |
| `@search`             | web_search | Live web search (`web_search`, `web_fetch`, `web_fetch_rendered`).                                       |
| `@agent`              | agent      | Full tool-calling agent (files, shell, git, Docker, SSH, Apple Reminders on macOS, ...). Iterates until the task is done. |
| `@sql`                | sql        | Generate and run SQL from natural language. Tools register when `sql_databases` is set.                  |
| `@logs`               | logs       | Log analysis: read logs, run shell/SSH, cross-reference with the web.                                    |
| `@discover`           | discover   | Multi-phase investigation: scope the system, probe areas concurrently, synthesize, optionally fix. A matching playbook replaces scoping with curated commands. |
| `@pipeline`           | pipeline   | Typed multi-step workflow with deterministic tools (no raw shell).                                       |
| `@scheduler`          | scheduler  | Turn natural language into recurring jobs (APScheduler).                                                 |
| `@monitor`            | monitor    | Watch a website for changes: snapshot, then poll on a schedule.                                          |
| `@review`             | review     | Read-only code review. Default `single` (one large-context pass); `deep` / `classic` still exist. Report written to disk. |
| `@plan`               | plan       | Investigate a repo, write a plan directory under `~/agent-forge/plans/`, wait for Approve / Keep drafting. |
| `@build`              | build      | Execute an approved plan with queued workers. `progress.md` resumes a later run. Undo/redo from the apply bundle. |
| `@research`           | research   | Parallel web research: a planner fans out sub-investigations, then merges a sourced report.              |
| `@coding`, `@code`    | coding     | Bulk code transforms with diff preview, confirm, snapshots, and undo.                                    |
| `@film`, `@movie`, `@movies` | film       | Movies and TV: TMDB lookup, local `film_db` library, recommend-similar.                                  |
| `@memo`               | _(none)_   | Save a note to this session: `@memo <note>` goes on the Session Canvas and is kept as a session instruction. Handled before routing, no model call. |
| `@conn`, `@connector` | connector  | External account connectors: Google (Gmail, Drive, BigQuery, YouTube), GitLab, and GitHub. See [connectors.md](connectors.md). |

A few that are worth more than one line:

- **`@qdrant`** (aliases: `@docs`, `@find`) searches the data you have indexed (see [the chunking guide](../chunking/README.md)). Filter to a source with `#name`; names resolve through `search.source_aliases` in `config.yaml`, and multiple tags combine with OR. Example: `@qdrant #api how do I authenticate? --brief`.
- **`@agent`** runs tools in a think-act-observe loop until the task is done. Destructive operations (delete, edit, ...) pause for a confirmation, with a "yes to all" option to auto-approve the rest of the run.
- **`@sql`** first calls `sql_extract_schema` (cached in Redis) to learn the tables, then generates and runs the query with `execute_sql`. A full schema saved to disk uses `sql_save_schema`. It can also `read_file` and `write_file`. A `#name` tag targets a specific database, and write queries (`INSERT`/`UPDATE`/`DELETE`) require confirmation. The SQL tools register when `sql_databases` in `config.yaml` has at least one entry (see [tools.md](tools.md#optional-sql-tools)).
- **`@pipeline`** uses purpose-built tools (`read_file`, `grep_text`, `find_files`, `search_knowledge_base`, `execute_sql`, `save_result` / `load_result`, `git_log` / `git_show`) instead of raw `shell`, and keeps a per-session result cache.
- **`@review`** is read-only (no `write_file` / `code_edit`). Default style is `single`: one large-context reviewer. `deep` runs specialists then merges; `classic` is the older concatenated pass. Pass a path and optional branch; the report is written to disk with a timestamped name. To apply findings, stay in chat and ask `@agent` (not `@review` or `@coding`).
- **`@plan`** investigates with read-only tools, then writes a directory under `~/agent-forge/plans/<slug>-<stamp>/`: `plan.md`, one `task-N-brief.md` per task, and a `progress.md` the controller owns. The gate is Approve / Keep drafting (Yes-all does not skip it). `@build` (or Approve) runs the tasks. Each worker writes `task-N-report.md`. Python updates `progress.md`, and a later `@build` skips tasks already marked `complete`. A blocked task stops the build; `@build` again retries it. After a build, **undo the build** restores pre-build files; **apply the changes again** writes the recorded bytes back. The bundle is `apply.json.gz` inside the directory. An older single-file plan (`*.md` with `*.apply.json.gz` beside it) still runs as before.
- **`@film`** (aliases `@movie`, `@movies`) looks up titles on TMDB, stores them in local SQLite `film_db`, named lists (`film_list_*`), and recommends similar titles. Semantic neighbors reuse Qdrant `media_fingerprints`. Simkl import is AUTH V2: `film_simkl_connect` then `film_simkl_import`.
- **`@coding`** (alias `@code`) is map-reduce: ripgrep discovery and regex narrowing are deterministic, only the per-file edit runs through an LLM, and those calls fan out in parallel. You get unified-diff preview cards, then a confirm, then verified writes with a snapshot. Undo a whole run with `@coding undo <id>`. A path argument is required. Do not send review.md here; use `@agent`.
- **`@research`** caps each sub-investigation with `research.max_tool_output` (5000 when the key is absent; the example sets 12000; `0` falls back to 5000) and `research.max_tokens` (131072). The token cap is applied to a copy of the profile. Page fetches clip on a heading. The sub-agent passes `query` on `web_fetch` so the extract returns the relevant sections.

Some modes depend on services that a [light deployment](architecture.md#deployment-presets-light-vs-full) may not run: `@qdrant` / `@docs` needs Qdrant (off when `AGENTFORGE_QDRANT=off`), and `@search` needs a configured web-search provider key. When the backing service is absent the mode is simply unavailable, not broken.

## Playbooks (`@discover`)

A playbook pairs read-only commands with a Jinja2 template for a known case, such as a full disk. `@discover` compares your prompt with the description and example phrasings of each one. When one is close enough, its commands run instead of probes the model makes up, and the template shapes the findings. Without a match, `@discover` works as usual.

Playbooks are defined in `playbooks.yaml`, their templates live in `markdown/playbooks/`. Use read-only commands only: nothing tells the model to leave them out. After a change, rebuild the index:

```bash
python -m agentforge.playbooks.cli reindex      # rebuild the Qdrant index
python -m agentforge.playbooks.cli list
python -m agentforge.playbooks.cli match "why is my disk full"   # the best match for a prompt
```

## Prompt refinement (optional)

Off by default. When `prompt_refinement.enabled` is set in `config.yaml`, AgentForge rewrites your **opening** prompt for clarity/grammar/facts before the model runs, using the `input-refiner` profile (a light model). It applies to the Prompt Lab (`/api/prompt-lab/run`, every call) and the agent endpoint (`/ws/chat`, the chat/agent/custom-agent modes, **first message of a session only** — follow-up turns are left as typed). Search/RAG modes are excluded; they already refine their *query* for embedding (the separate `refinement.input_enabled` setting).

The original is always kept: the lab response carries `original_prompt` + `refined_prompt` (set only when the text actually changed), and the agent emits a `prompt.refined` event. A refiner failure never breaks the run — it falls back to the original prompt.

## Custom agents

Custom agents are focused presets defined in `custom_agents.yaml` (copy from `custom_agents.example.yaml`) and loaded at startup. Each is an `@agent`-style loop restricted to a curated tool allowlist and a task-specific system prompt. Edit the file and restart to add your own.

| Prefix      | Agent          | Purpose                                                            |
| ----------- | -------------- | ------------------------------------------------------------------ |
| `@docker`   | docker-ops     | Docker container and Compose management                            |
| `@debug`    | debug          | Systematic root-cause investigation across logs, code, and infra   |
| `@security` | security-audit | Security scan: secrets, dependencies, Docker, SSL, configurations  |
| `@perf`     | perf-analysis  | Performance profiling: slow queries, resource bottlenecks, latency |
| `@health`   | infra-health   | Full-stack infrastructure health check                             |
| `@test`     | test-mode      | Run tests, diagnose failures, and suggest fixes                    |
| `@api`      | api-test       | API endpoint testing, validation, and exploration                  |
| `@notes`    | notes          | Personal memory assistant: `kb_search` + Apple Reminders + optional local read/web |
| `@trip`, `@tripplanner` | trip | Timed itinerary + interactive OpenRouteService map (driving-car / walking) |
| `@design`   | design         | One web page per chat, built from the web UI's Tinker components and shown next to the chat |
| `@browser`  | browser        | Test a website in a temporary Chrome that you can watch and take over |

Add private agents such as `@felix` in your gitignored `custom_agents.yaml` after copying `custom_agents.example.yaml`. See [plugin-authoring.md](plugin-authoring.md).

The `@notes` agent targets AgentForge Notes sessions (`source=notes`) and prefers `reminders_*` tools for system Reminders (due dates, lists, completion) while using `kb_search` for indexed note text. Requires a Mac worker when using split dispatch.

**`@trip`** (alias `@tripplanner`) geocodes origin/destination/stops with OpenRouteService, builds a timed itinerary (`driving-car` or `foot-walking`), and publishes an interactive Leaflet map at `/trips/{uuid}`. Needs `ORS_API_KEY` (or `tools.ors.api_key`). The map re-routes on the server when you toggle a stop — the ORS key never reaches the browser. Place photos come from `wiki_place_image` (Wikipedia REST), not invented URLs. Tools: [tools.md — OpenRouteService](tools.md#openrouteservice-trips). HTTP: [api.md — Trips](api.md#trips).

**`@design`** builds one page per chat and shows it in a panel next to the conversation. Every change is a new version. "Undo that" and "go back to version 3" work from the chat, and the panel can restore a version too. A page is private to the owner of the chat. The web UI sends the list of components it can render with every `@design` prompt, so the first one has to come from there. The server checks a page before saving it: known components and props, theme fonts only, at most 100 KB. A page may run its own inline JavaScript, without libraries or requests. Colours are theme variables, unless the page declares `data-page-theme="dark"` or `"light"`: then any colour is allowed, the panel shows that theme only and the components can be restyled to match. Ask for a look and you get a dark one unless you say light. The page runs in a sandboxed frame. A submitted form shows its values on the page and sends nothing. Tools: [tools.md — Design](tools.md#design). HTTP: [api.md — Designs](api.md#designs).

With `tool_screenshots: 3` on a custom agent, the model sees full-page screenshots of up to 3 pages per run: every page it fetches with `web_fetch_rendered`, plus, while the chat has no design page yet, the first URL in the prompt, rendered before the model starts. Screenshots are scaled to 1280 px wide and cut at 4000 px. Attaching your own image skips the automatic render. A blocked or failed render shows a warning and the run continues with text. Set it only on an agent whose profile reads images; `0` or no key turns it off.

The chat UI lists whatever agents are currently configured (it reads `GET /api/agents`), so your set may differ from the defaults above.

A session created with `source=afemail` runs `@afemail` when the message has no mode prefix. An explicit `@search`, `@agent`, or another custom alias still wins. A leading `@` that matches nothing still returns the unknown-prefix error.

**`@browser`** tests a website in a temporary Chrome on your own machine: forms, logins, GET requests, whole flows. The panel next to the chat shows the live page, every step and the verdict, and `/browser/{session_id}` shows the same in its own tab. "Take over" gives you mouse and keyboard, for example to sign in yourself. The agent waits until you hand back, for at most 5 minutes per step. Chrome starts with an empty profile and leaves nothing behind. Each machine has one browser: a new chat of yours takes it over once the last test is finished. It asks before it opens a private address or changes something on a host that is not in `browser.allowed_hosts`. It uploads a file when you write its full path in the prompt. It only signs in with credentials you gave it, and does not reset a password after a failed login. A finished run can be downloaded as a test for Python (pytest), JavaScript or TypeScript, and "Try it" runs the chosen steps again. Needs a local worker on a machine with Chrome. Setup and tools: [tools.md — Browser](tools.md#browser). HTTP: [api.md — Browser runs](api.md#browser-runs).

## Connectors (`@conn`)

`@conn` reaches external accounts you have linked, with multi-account support. Three connectors ship: **Google** (one OAuth connection where you pick the products. Gmail, Drive, BigQuery, YouTube), **GitLab** (a personal access token with a read/write toggle and the full `gitlab_*` toolset), and **GitHub** (a personal access token, github.com-only, reusing the `gh` CLI with a read/write toggle). Each connection gets a label that doubles as a `#hashtag` for targeting (`@conn #work-gitlab list my open MRs`); without a tag the mode routes by keyword and recency, and you can also address a connector directly (`@google`, `@gitlab`, `@github`). Connector tools run in-process (they are bound to each connection's credentials) rather than on the worker queue. Setup is in [connectors.md](connectors.md).

## See also

- [tools.md](tools.md): the individual tools each agent mode can call.
- [api-examples.md](api-examples.md): sending a prompt with a mode, `#source`, and `--flags`.
