# Tools

The tool-calling modes (`@agent`, `@logs`, the custom agents, and others) reach the world through a registry of built-in tools.
This page lists every tool agent-forge ships, grouped by the module it lives in (`agentforge/tools/`).

The exact set exposed on any one run depends on the mode and the active profile: `@chat` gets none, `@agent` and `@pipeline` get the full set, `@logs`/`@search` get a focused subset, and custom agents get only their allowlist. Some tools are credential-gated and only appear when their key or config is set (TMDB, cloud storage, SQL). Plugins can add more (see [Plugins and availability](#plugins-and-availability)).

## Filesystem

| Tool               | Description                                      |
| ------------------ | ------------------------------------------------ |
| `read_file`        | Read file contents                               |
| `read_dir`         | List directory contents                          |
| `file_info`        | File metadata (size, modified time, permissions) |
| `write_file`       | Write content to a file                          |
| `append_file`      | Append content to an existing file               |
| `create_directory` | Create a directory                               |
| `copy_file`        | Copy a file or directory                         |
| `move_file`        | Move or rename a file or directory               |
| `delete_file`      | Delete a file (asks for confirmation)            |
| `find_files`       | Recursive file search by name or pattern         |
| `find_large_files` | Find files over a size threshold                 |
| `dir_size`         | Calculate a directory's total size               |
| `grep_text`        | Search file contents with a regex                |

## System

| Tool              | Description                                |
| ----------------- | ------------------------------------------ |
| `system_overview` | OS, kernel, hostname, architecture, uptime |
| `cpu_info`        | CPU details and load                       |
| `memory_info`     | RAM, swap, and cache usage                 |
| `disk_usage`      | Disk space per filesystem                  |
| `disk_io`         | Disk I/O statistics (Linux)                |
| `gpu_info`        | GPU info and utilization                   |
| `process_list`    | Top processes by CPU/memory                |
| `service_status`  | systemd service status (Linux)             |
| `network_info`    | Network interfaces, DNS, and ports         |
| `temperatures`    | Hardware temperature readings              |

## Shell

| Tool    | Description                                               |
| ------- | --------------------------------------------------------- |
| `shell` | Run a shell command locally (guarded by a command policy) |

`shell` runs a command string (`shell=True`). **Policy first:** `tools.shell.permissions` (YAML) plus optional runtime overrides (`/api/permissions/*`) gate allowlist / denylist / confirm **before** CommandGuard. Then the destructive-command guard fails **closed** (unknown → treat as destructive and pause for confirmation). Sudo is never read from disk; if a command needs it, you're prompted interactively (WebSocket+API). Auto-elevating root-owned actions is opt-in via `tools.shell.auto_sudo`. See [SECURITY.md](SECURITY.md#command-permissions-shell--ssh).

On macOS, `shell` rewrites GNU `stat -c %s` and `--format=%s` to `stat -f '%z'` before the command runs. Other `stat` formats are left alone. When a rewrite changes the command, the server emits `tool.call.revised` and stores the command that ran.

In split mode the agent prompt describes the worker that runs `shell`, not the container that built the prompt. Each worker publishes that description at startup (`agentforge:host-context:{role}`). If that publish is missing, the prompt says the OS is unknown.

## Actions

| Tool     | Description                                      |
| -------- | ------------------------------------------------ |
| `action` | Run one named argv template (`shell=False`)      |

`action(name, args, cwd="")`. Slot values go in `args`, for example `{"path": "/etc/hosts"}`. Built-in names:

- `file-size` runs `stat -f %z` on macOS and `stat -c %s` on Linux
- `file-bytes` runs `wc -c`
- `git-status` runs `git -C {path} status --short`
- `git-log` runs `git log -n {n} --oneline`. `n` is 1–50, default 20

`tools.actions.allow` replaces that list. A `darwin` or `linux` argv wins over `argv` on that OS. `tools.actions.timeout` defaults to 30 seconds. The tool is not on the built-in `@agent` list. Add `action` to a custom agent's `tools:` entry. Removing `shell` from that list is a separate choice.

## Docker

| Tool                     | Description                        |
| ------------------------ | ---------------------------------- |
| `docker_ps`              | List containers                    |
| `docker_logs`            | Container logs (tail limited)      |
| `docker_stats`           | Live container resource usage      |
| `docker_inspect`         | Container or image configuration   |
| `docker_images`          | List local images                  |
| `docker_volumes`         | List volumes                       |
| `docker_networks`        | List networks                      |
| `docker_df`              | Docker disk usage                  |
| `docker_compose_status`  | Compose project status             |
| `docker_cleanup_preview` | Preview what a prune would reclaim |
| `docker_start` / `docker_stop` / `docker_restart` | Start, stop or restart one container (confirms) |
| `docker_compose_up` / `docker_compose_down` | Start or stop a Compose project (confirms) |
| `docker_network_create` / `docker_network_rm` | Create or remove a network (confirms) |

## Git

| Tool         | Description                               |
| ------------ | ----------------------------------------- |
| `git_clone`  | Clone a repository                        |
| `git_status` | Working tree status                       |
| `git_log`    | Commit history                            |
| `git_show`   | Show a commit (changed files and/or diff) |
| `git_diff`   | Show uncommitted working-tree changes     |

## SSH and remote

| Tool           | Description                         |
| -------------- | ----------------------------------- |
| `ssh`          | Run a command on a remote host      |
| `health_check` | Check a remote host's health        |
| `scp`          | Copy files to or from a remote host |
| `rsync`        | Sync files or directories remotely  |
| `ssh_keygen`   | Generate or inspect SSH keys        |

Hosts must be on `tools.ssh.allowed_hosts`. Remote **command strings** use the same permission modes as shell (`tools.ssh.permissions` + runtime overrides); host allowlisting is separate from command policy. See [SECURITY.md](SECURITY.md#command-permissions-shell--ssh).

## Network and diagnostics

| Tool            | Description                            |
| --------------- | -------------------------------------- |
| `download_file` | Download a file from a URL             |
| `curl_fetch`    | Make an HTTP request with curl         |
| `dns_lookup`    | DNS resolution (A, AAAA, MX, TXT, ...) |
| `net_probe`     | Ping and port probe for a host         |
| `http_check`    | HTTP endpoint health/response check    |

`download_file` and `curl_fetch` validate URLs against SSRF patterns (link-local, loopback, and reserved ranges are blocked!).

## Web

| Tool                 | Description                                      |
| -------------------- | ------------------------------------------------ |
| `web_search`         | Search the web and return results                |
| `web_fetch`          | Fetch and extract a page as text                 |
| `web_fetch_rendered` | Fetch a page via headless browser (SPA-friendly) |
| `web_screengrab`     | Screenshot a rendered page                       |
| `web_fetch_scrapling`| GET a page directly and return markdown          |

**Providers.** Ollama, Brave and Tavily, each with its own block under `tools.web_search` (`enabled`, `api_key`, `max_results`). A rate-limited search provider is put on a cooldown in Redis, and the next one in `provider_fallbacks` takes over.

`web_fetch(url, query="")`. `query` asks the provider for the sections that match that text. Tavily returns those chunks joined with `[...]`. Omit `query` for the whole page. A failed fetch is not tried on another provider, and the same URL is not fetched again until the failure cache expires. HTML is converted to article markdown (nav, footer, and scripts dropped). A length cap cuts on a heading or a blank line. `tools.web_search.<provider>.fetch_max_chars` is that cap when the provider served the page.

`web_fetch_rendered` asks the sidecar for the article or main element (`layout=true`) and uses the same markdown cleanup. Website monitor extracts still hash the collapsed body.

`web_search`, `web_fetch`, `web_fetch_rendered`, and `web_screengrab` run in the sidecar (locality `remote`). See [Plugins and availability](#plugins-and-availability). The sidecar validates targets (no private/loopback/link-local URLs unless `SIDECAR_ALLOW_PRIVATE_URLS=1`) and requires `X-Sidecar-Token` when `SIDECAR_AUTH_TOKEN` is set. See [SECURITY.md](SECURITY.md) for more.

`web_fetch_scrapling` runs on the worker. It GETs the URL through Scrapling's `Fetcher` (curl_cffi with Chrome TLS impersonation) and converts the HTML to markdown. It does not execute JavaScript. Use `web_fetch_rendered` for SPAs. It takes an optional CSS `selector` and a `max_chars` cap (default 8000, max 64000). The cap cuts on a heading or a blank line. Needs the `scrapling[rag]` extra; without it the tool is registered but errors when called.

## OpenRouteService (trips)

Geocoding, driving/walking directions, and POIs for the `@trip` agent. Always registered; each tool errors until `ORS_API_KEY` or `tools.ors.api_key` is set. Coordinates are `[lat, lon]` (ORS itself uses `[lon, lat]`; the client converts). The key never goes to the browser — the map page re-routes through `/api/trips/{id}/route`. ORS calls retry on 429/502/503. `wiki_place_image` hits the Wikipedia REST summary API (needs a real User-Agent); do not invent image URLs.

| Tool            | Description                                              |
| --------------- | -------------------------------------------------------- |
| `ors_geocode`   | Forward geocode an address or place                      |
| `ors_reverse`   | Reverse geocode lat/lon to a label                       |
| `ors_route`     | `driving-car` or `foot-walking` through ordered waypoints |
| `ors_pois`      | POIs near a point or along a route linestring            |
| `trip_publish`  | Persist a trip and return `/trips/{uuid}`                |
| `trip_get`      | Load a published trip JSON                               |
| `wiki_place_image` | Wikimedia thumbnail for a place name (never invent URLs) |

## Design

Read and change the page of the current `@design` chat. The tools route to the `remote` role and call the web service, which checks the page and stores the version. A save names the version it is based on and is refused when the page has changed since.

| Tool             | Description                                |
| ---------------- | ------------------------------------------ |
| `design_get`     | Read the current page or an older version  |
| `design_save`    | Save a whole page as a new version         |
| `design_edit`    | Replace exact passages, all or none        |
| `design_history` | List the versions and what changed in each |
| `design_revert`  | Copy an older version to a new one         |
| `design_component_save` | Save a draft of a component         |

Component drafts can come from a Tinker Lab checkout and go back into it. Set `design.tinker_lab_path` in `framework-config.yaml` on the worker that has the files.

| Tool         | Description                                                                        |
| ------------ | ---------------------------------------------------------------------------------- |
| `lab_list`   | List the component files                                                           |
| `lab_read`   | Read a component without making a draft                                            |
| `lab_import` | Copy a component and its styles into a draft                                       |
| `lab_check`  | Format, lint and typecheck drafts in a copy of the checkout                        |
| `lab_apply`  | Check, test and write drafts into the checkout (always asks, also after "yes to all") |

## Browser

Test a website in a temporary Chrome, for `@browser` chats in the web UI. Chrome runs on the machine of a local worker. The tools call the web service, which passes each step on to that machine.

| Tool              | Description                                                            |
| ----------------- | ---------------------------------------------------------------------- |
| `browser_start`   | Open Chrome at a URL and begin a run                                   |
| `browser_read`    | Read the page as an outline with a number for each element, or the network and console log |
| `browser_act`     | Click, fill, select, tick, press, scroll, upload a file or go to another page |
| `browser_secret`  | Ask you for a password and type it. The model never sees it            |
| `browser_check`   | Check the address, a text, an element, a status or the console         |
| `browser_request` | Send a GET request with the cookies of the page                        |
| `browser_finish`  | End the run. The verdict comes from the checks, not from the model     |

The model points at an element by its number. A number that is not on the page is refused. A check that most likely aims at the wrong element is sent back once and not counted.

To set it up:

1. Set the same `AGENTFORGE_INTERNAL_TOKEN` for the web app and the worker. Without it the web app accepts no browser.
2. Copy the `browser` block from `framework-config.example.yaml` to `framework-config.yaml` on the server and on the worker's machine, with `enabled: true`.
3. Copy the `browser` entry from `custom_agents.example.yaml` to `custom_agents.yaml`.
4. Install Google Chrome on the worker's machine, then run `scripts/setup-local-worker.sh install` there and restart the web app.

`AGENTFORGE_BROWSER_CHANNEL` picks another installed browser, such as `chromium` or `msedge`. What the browser may open is described in [SECURITY.md](SECURITY.md#live-browser-tests-browser).

## CLI helpers

| Tool                 | Description                               |
| -------------------- | ----------------------------------------- |
| `jq_query`           | Query JSON with a jq expression           |
| `jq_transform`       | Transform JSON with jq                    |
| `yq_query`           | Query YAML/TOML/XML with yq               |
| `yq_convert`         | Convert between YAML, JSON, TOML, and XML |
| `tree_view`          | Directory tree visualization              |
| `gh_command`         | Run GitHub CLI commands                   |
| `ncdu_report`        | Disk usage analysis                       |
| `ytdlp_info`         | Get video metadata (yt-dlp)               |
| `ytdlp_download`     | Download video or audio                   |
| `ytdlp_list_formats` | List available formats for a video        |

## Code editing

| Tool           | Description                                         |
| -------------- | --------------------------------------------------- |
| `code_edit`    | File edit with verification (confirms). `old_text` and `new_text` replace exact text without a model, `instruction` has a model write the whole file again |
| `revert_file`  | Restore a file from its snapshot (confirms)         |
| `revert_lines` | Revert a line range from a snapshot (confirms)      |

## Code quality and testing

| Tool           | Description                                                      |
| -------------- | ---------------------------------------------------------------- |
| `linter_run`   | Run linters, formatters, type checkers. Groups or `tool_name=` (ruff, black, isort, flake8, mypy, eslint, …; known-tool map if not in config) |
| `test_runner`  | Run tests in Docker (pytest/jest/vitest), parse results          |
| `k6_load_test` | k6 HTTP load testing: latency, throughput, error rates           |

## Archives and data

| Tool              | Description                                          |
| ----------------- | ---------------------------------------------------- |
| `archive_create`  | Create a tar/zip archive                             |
| `archive_extract` | Extract an archive                                   |
| `diff_files`      | Compare two files (text, JSON, CSV, YAML, TOML, ...) |

`archive_extract` validates each member's path before writing, so zip-slip / tar-slip archives can't escape the target directory.

## Media

| Tool             | Description                                    |
| ---------------- | ---------------------------------------------- |
| `video_convert`  | Convert/trim video, create GIFs (ffmpeg)       |
| `image_convert`  | Convert image formats                          |
| `image_resize`   | Resize images by dimensions or percentage      |
| `image_optimize` | Compress images for the web                    |
| `image_metadata` | Extract EXIF, dimensions, camera info          |
| `generate_icons` | Generate a favicon/app-icon set from one image |
| `image_analyze`  | Describe an image with the `vision` profile    |

`image_analyze` reads a local raster image (png / jpg / webp / gif / bmp / tiff, 20 MB cap) and sends it to the `vision` profile with an optional `question`. A path mentioned in a prompt is not attached by itself, and `read_file` on an image returns binary — call this tool instead.

## Audio

| Tool                    | Description                                |
| ----------------------- | ------------------------------------------ |
| `ardour_extract_ranges` | Extract time ranges from an Ardour session |
| `audio_concat`          | Concatenate multiple audio files           |

## Logs

| Tool           | Description                                        |
| -------------- | -------------------------------------------------- |
| `analyze_logs` | Parse a log file: extract errors, patterns, health |

## Notifications

| Tool            | Description                                            |
| --------------- | ------------------------------------------------------ |
| `notify`        | Send a desktop notification (macOS, terminal-notifier) |
| `notify_list`   | List delivered notifications by group                  |
| `notify_remove` | Dismiss notifications by group                         |

`notify`'s click-to-`-execute` action is gated behind `tools.notify.allow_execute` (default off), so a notification can't run an arbitrary command unless you opt in.

## Apple Reminders (macOS)

Manage macOS/iCloud Reminders from agent modes. Available in `@agent`, `@pipeline`, and custom agents that allowlist the tools (e.g., `@notes`). Requires a Mac with Reminders access. In **split**: dispatch the tools cross-dispatch to the native `local` worker (`agentforge:tools:local`).

| Tool                 | Description                                                             |
| -------------------- |-------------------------------------------------------------------------|
| `reminders_status`   | Check Reminders authorization                                           |
| `reminders_lists`    | List all lists, or open reminders in one list                           |
| `reminders_find`     | Search reminders by title                                               |
| `reminders_show`     | Filtered view: `today`, `tomorrow`, `overdue`, `open`, `all`, or a date |
| `reminders_add`      | Create a reminder (title, list, due date, notes, priority, repeat)      |
| `reminders_edit`     | Update title, list, due date, notes, priority, completion               |
| `reminders_complete` | Mark one or more reminders done (IDs or exact titles)                   |
| `reminders_delete`   | Delete reminders (IDs or exact titles; asks for confirmation)           |

**Backend:** prefers [`remindctl`](https://github.com/steipete/remindctl) (`brew install steipete/tap/remindctl`) for EventKit APIs, date filters, and richer fields. Falls back to `osascript` when `remindctl` is not on `PATH` (basic CRUD only).
**Due dates:** pass `tomorrow`, `today`, or `tomorrow 09:00` — the tool resolves relative dates server-side. Past absolute ISO dates are rejected.
**Delete/complete:** pass reminder IDs from `reminders_show` output, or exact titles (resolved automatically against open reminders).
**Permissions:** grant the terminal app running the Mac worker access in **System Settings → Privacy & Security → Reminders**. Run `remindctl status` on the Mac to verify.
**Split deploy:** register the tools on every worker (including Linux remotes) so the agent loop can route calls to the Mac worker. Pin `reminders_*` to role `local` in `tool_routing.local.yaml` if you customize routing. See [local-domains.md](local-domains.md#native-local-worker-optional).

## Infrastructure

Inspect the stack's own datastores. They reach Qdrant via `QDRANT_HOST`/`QDRANT_PORT` and Redis via `REDIS_URL`.

| Tool            | Description                                                       |
| --------------- | ----------------------------------------------------------------- |
| `qdrant_admin`  | Inspect Qdrant: collections, info, sample points, counts, sources |
| `redis_inspect` | Inspect Redis: info, keys, get, dbsize, memory stats (read-only)  |

## TMDB (movies and TV)

Structured movie, TV, and person lookups from [The Movie Database](https://www.themoviedb.org/). Always registered, but every tool errors until a TMDB credential is set: either a (free) v3 API key or a v4 API Read Access Token, supplied via the `TMDB_API_KEY` environment variable or `tools.tmdb.api_key` in `framework-config.yaml`. `@search` prefers these over web search for entertainment queries.

| Tool             | Description                                      |
| ---------------- | ------------------------------------------------ |
| `movie_search`   | Search movies by title (optional year)           |
| `movie_details`  | Full movie info: cast, director, runtime, rating |
| `tv_search`      | Search TV shows by title                         |
| `tv_details`     | Full TV show info: seasons, cast, rating         |
| `person_search`  | Search actors, directors, crew                   |
| `person_details` | Full bio and filmography                         |
| `trending_media` | What's trending now (movie, tv, person, or all)  |
| `multi_search`   | Search movies, TV, and people at once            |
| `tv_season`      | One season's episode list (titles, air dates)    |
| `tv_episode`     | One episode: plot, director, guest cast          |
| `watch_providers`| Stream / rent / buy by region (JustWatch)        |

## Decision (Clef)

| Tool     | Description                                            |
| -------- | ------------------------------------------------------ |
| `decide` | Score a state against named questions, returns odds    |

`decide` calls Ollama's `POST /v1/systemone` — a decision pass, not a chat completion. It returns probabilities for `choice`, `noul` (yes/no), and `score` questions (1-64 of them), with up to 4 images (4 MiB each, 8 MiB total). `clef:cloud` needs an Ollama server at **0.40.6** or later; an older one returns `404 page not found`.

## Session notes

| Tool           | Description                                                                       |
| -------------- | --------------------------------------------------------------------------------- |
| `session_note` | Save a note to the Session Canvas and as an instruction for the session (confirms) |

For "make a note" and "remember this" requests. A note has at most 500 characters and belongs to that chat only. With `remember: false` it goes on the canvas without becoming an instruction. To save one yourself without a model call, use `@memo` (see [modes.md](modes.md#built-in-modes)).

## Sub-agents

| Tool           | Description                                                              |
| -------------- | ------------------------------------------------------------------------ |
| `spawn_agents` | Hand independent parts of a prompt to sub-agents that run in the background |

Each sub-agent runs in its own child chat session, so the main chat stays free. One combined reply posts by itself once the last one ends.

- Off by default. Turn it on with `sub_agents.enabled` in `framework-config.yaml`.
- Offered to `@agent` and `@search` runs in the web UI only. Sub-agents run in the same mode, so those of `@search` only get its web tools. Not offered to other modes, other clients, incognito chats, or a sub-agent itself. While it is offered, the `parallel` planner stays out.
- 2 to `sub_agents.max_per_group` tasks per call, and one group at a time per chat.
- With `sub_agents.start: ask`, the chat asks before anything starts. "This session" does not answer that question.
- Confirmations and password prompts of a sub-agent show up in the main chat.

## Film library (`@film`)

| Tool                                           | Description                               |
| ---------------------------------------------- | ----------------------------------------- |
| `film_add` / `film_get` / `film_search`        | Add, read, and search the local library   |
| `film_add_season` / `film_get_season`          | Store and read a show's season + episodes |
| `film_stats`                                   | Library counts by type and status         |
| `film_set_status`                              | Set watch status on a title or a list     |
| `film_lists`                                   | List the named lists                      |
| `film_list_create` / `_show` / `_delete`       | Create, read, and drop a list             |
| `film_list_add` / `_remove` / `_clear`         | Move titles in and out of a list          |
| `film_recommend`                               | Similar titles from Qdrant neighbours     |
| `film_recommend_ai`                            | Recommendations via a nested agent pass   |
| `film_simkl_connect` / `film_simkl_import`     | Link a Simkl account and import its items |

Backed by a local SQLite database (`tools.film.db_path`, or `AGENTFORGE_FILM_DB`) plus TMDB for lookups. Semantic neighbours reuse the Qdrant `media_fingerprints` collection, and recommendations degrade to TMDB-only when Qdrant is absent. Simkl import is OAuth (AUTH V2 + PKCE): open `GET /api/film/simkl/connect`, approve, then run `film_simkl_import`.

## Cloud storage (optional)

Put.io and Premiumize.me file and transfer management. These register only when their credentials are set: the Put.io tools need `PUTIO_TOKEN`, the Premiumize tools need `PREMIUMIZE_API_KEY`. With neither, none appear.

| Tool                         | Service    | Description                                |
| ---------------------------- | ---------- | ------------------------------------------ |
| `putio_list_files`           | Put.io     | List files in a folder                     |
| `putio_list_recursive`       | Put.io     | Recursively list a folder tree             |
| `putio_search_files`         | Put.io     | Search files by name                       |
| `putio_add_transfer`         | Put.io     | Add a magnet/URL transfer                  |
| `putio_list_transfers`       | Put.io     | List active/recent transfers               |
| `putio_clean_transfers`      | Put.io     | Clear completed/errored transfers          |
| `putio_cancel_transfers`     | Put.io     | Cancel active transfers (confirms)         |
| `putio_delete_files`         | Put.io     | Delete files (confirms)                    |
| `putio_delete_empty_folders` | Put.io     | Delete empty folders (confirms)            |
| `putio_get_download_url`     | Put.io     | Resolve a file to a direct download URL    |
| `premiumize_list_files`      | Premiumize | List files/folders                         |
| `premiumize_search_files`    | Premiumize | Search files by name                       |
| `premiumize_add_transfer`    | Premiumize | Add a transfer                             |
| `premiumize_list_transfers`  | Premiumize | List transfers                             |
| `premiumize_get_direct_link` | Premiumize | Resolve a hoster URL to a direct link      |
| `premiumize_check_links`     | Premiumize | Check URLs against the debrid cache        |
| `premiumize_delete_item`     | Premiumize | Delete an item (confirms)                  |
| `check_hoster_availability`  | Premiumize | Check whether a hoster URL is downloadable |

## Optional SQL tools

These ship with the package and back `@sql`. They register when `sql_databases` in `config.yaml` has at least one database. No `AGENTFORGE_TOOL_PLUGINS` entry is required. The separate `databases` block is only for the chunking introspect (`agentforge-chunk-db`).

| Tool                 | Description                                                          |
| -------------------- | -------------------------------------------------------------------- |
| `sql_extract_schema` | Extract the full schema (tables, columns, PKs, FKs), cached in Redis |
| `sql_save_schema`    | Write that schema to a Markdown file without the model regenerating it |
| `execute_sql`        | Run a SQL query (row-capped; writes confirm)                         |
| `db_query_plan`      | `EXPLAIN ANALYZE`: execution plan, index usage, timing               |

## Direct tool-run API

IDE clients (and scripts) can invoke allowlisted tools **without** a chat session or LLM loop:

- `POST /api/tools/run` — body `{ "tool": "linter_run", "args": { ... }, "wait": true }`
- `GET /api/tools/run/{job_id}` — poll when `wait` is false
- `GET /api/tools/run-allowlist` — names + resolved worker roles

Dispatch reuses the same path as agent tool calls:

| `dispatch.mode` / env | Where it runs |
| --------------------- | ------------- |
| `in_process`          | Web/runtime registry on this process |
| `split`               | SAQ tools queue for the tool's role (`local` → macOS/native worker, `remote` → container workers) |

Default allowlist is quality/git/docker oriented (`linter_run`, `test_runner`, `k6_load_test`, selected `docker_*` / `git_*`). Extend with `tools_run.allowed_tools` in `config.yaml` or `AGENTFORGE_TOOLS_RUN_ALLOW`. `shell` and `ssh` stay off unless you add them deliberately.

For IntelliJ Quality (lint/format/typecheck/test), prefer this API over spawning processes inside the IDE so PATH, Docker socket, and shell policy match the native tools worker. Pass `args.tool_name` (`black`, `isort`, `flake8`, `mypy`, …) or a quality `group` (`lint` / `format` / `type` / `all`). Ensure `scripts/setup-local-worker.sh` (or the launchd plist) is running when `dispatch.mode` is `split`.

Full request/response shapes: [api.md — Direct tool run](api.md#direct-tool-run).

## Plugins and availability

- **Tool lists.** A mode or custom agent can only call the tools on its list. Others are refused before they run.
- **Locality.** Most tools run on the host (locality `local`). The web tools (`web_search`, `web_fetch`, `web_fetch_rendered`, `web_screengrab`) run `remote`, in the scraper sidecar. Routing is set in `tool_routing.yaml`.
- **Confirmation.** Destructive tools pause for approval: `delete_file`, `code_edit`, `revert_file`, `revert_lines`, the `docker_*` tools that change something, SQL writes, and the Put.io/Premiumize delete + cancel tools. The chat UI shows a dialog with a "yes to all" option for the rest of a run. `write_file` and `append_file` do not ask inside the folders of `file_write.auto_accept_paths` (default `/tmp`).
- **Credentials.** Some tools only register (or only work) once their secret is set: TMDB (`TMDB_API_KEY`), Put.io (`PUTIO_TOKEN`), Premiumize (`PREMIUMIZE_API_KEY`), and the SQL tools (`sql_databases` in `config.yaml`). The infra tools (`qdrant_admin`, `redis_inspect`) talk to the stack's own Qdrant/Redis, no extra secret.
- **External binaries.** Some tools shell out and only work if the binary is present: `ffmpeg` (video), ImageMagick (images, icons), `yt-dlp`, `jq`/`yq`, `ncdu`, `tree`, `gh`, `k6`, `ripgrep`, `remindctl` (Apple Reminders, macOS), `terminal-notifier` (desktop notifications, macOS). Missing binaries fail that one tool, not the run.
- **Adding tools.** Third-party packages register their own via a `register(registry)` entry point under the `agentforge.tools` group, or the `AGENTFORGE_TOOL_PLUGINS` env var. See [plugin-authoring.md](plugin-authoring.md).
- **Direct REST.** Allowlisted tools can also run outside the agent loop via `/api/tools/run` (see [Direct tool-run API](#direct-tool-run-api)).

## See also

- [modes.md](modes.md): which mode exposes which tools.
- [api-examples.md](api-examples.md): driving a tool-calling run over the WebSocket.
- [api.md](api.md#direct-tool-run): direct tool execution for IDEs.
