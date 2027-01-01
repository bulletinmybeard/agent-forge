# Configuration

AgentForge reads two YAML files at the repo root plus one model file per provider. All of them are gitignored. Copy them from the committed `*.example.yaml` templates; `scripts/deploy-local.sh` does that for the first two on its first run.

| File                                 | Holds                                                                     |
| ------------------------------------ | ------------------------------------------------------------------------- |
| `config.yaml`                        | App settings: Qdrant, search, memory, per-mode toggles, the API-key list  |
| `framework-config.yaml`              | Backends, credentials, named profiles, tool settings, size and round caps |
| `profiles/providers/<provider>.yaml` | Which model each capability tier uses on that provider                    |
| `custom_agents.yaml`                 | Your custom agents (see [modes.md](modes.md#custom-agents))               |
| `tool_routing.local.yaml`            | Your own tool routing (see [plugin-authoring.md](plugin-authoring.md#private-overlays)) |
| `deploy.local.env` / `deploy.env`    | Settings of the local / remote deploy scripts (see [local-domains.md](local-domains.md#deployenv)) |

Environment variables override matching keys (`OLLAMA_HOST`, `DEEPINFRA_API_KEY`, `AGENTFORGE_PROVIDER`, ...). Restart the stack after a change.

## Provider profiles

Every role (`agent`, `fast`, `sql`, ...) is a named profile in `framework-config.yaml` that points at a capability tier (`light`, `general`, `heavy`, ...). The provider file says which model a tier means. That is why one `ai.provider_override` switches the whole stack.

Copy the providers you actually use:

```bash
cp profiles/providers/ollama.example.yaml profiles/providers/ollama.yaml
```

**`ollama.yaml` is the minimum.** Ollama is the default provider and the base layer every tier falls back to. The others are optional; `profiles/providers/` has a template for each. You only need one if you set `AGENTFORGE_PROVIDER` (or `ai.provider_override`) to it. With only `ollama.yaml` present, `/api/providers` lists Ollama as the sole provider. The loader skips `*.example.yaml`.

Embeddings default to local Ollama, whatever the prompts use. Move them to a cloud embedder too if you want to run without Ollama.

A client can override model, temperature and `max_tokens` per role for one session with `overrides.profiles` (see [api.md](api.md#the-agent-websocket-wschat)). To compare models across providers, see [model-catalog.md](model-catalog.md).

### Codex and Gemini

These two run a CLI with the account signed in there, not an API key. The CLI runs on the local worker, never in the containers.

| Provider | CLI                     | Before the first run, on the worker's machine                                  |
| -------- | ----------------------- | ------------------------------------------------------------------------------ |
| `codex`  | `codex` (Codex CLI)     | `codex login`                                                                  |
| `gemini` | `agy` (Antigravity CLI) | `agy login`, then `agy plugin install <repo>/agentforge/backends/gemini_guard` |

- The guard plugin stops `agy` from using its own shell, file and browser tools in AgentForge runs. Without it the provider refuses to run.
- If the worker does not find the CLI, set `AGENTFORGE_CODEX_BIN` or `AGENTFORGE_AGY_BIN` there.
- Replies arrive whole, not streamed. `temperature`, `max_tokens` and the other sampling settings have no effect.
- `codex.yaml` and `gemini.yaml` can have `efforts` and `effort_maps`, like `ollama.yaml`. The `efforts` list must be the same in every file that has one.

## Size and round caps

Caps are config, not code. They live in `framework-config.yaml`, and `0` means no cap.

| Block          | Caps                                                                              |
| -------------- | --------------------------------------------------------------------------------- |
| `tool_output:` | One tool result, per run type (`default`, `agent`, `logs`, `sql`, `custom_agent`) |
| `iterations:`  | Rounds of the agent loop, per mode. All are `0` by default                        |
| `limits:`      | History, file, web, mail, cache and log sizes                                     |

A custom agent can set its own `max_tool_output` and `max_iterations`. `@research` has its own block, `research:`.

## Wait limits

`system_timeouts:` in `config.yaml` holds the core waits in seconds. A missing or invalid value uses the default.

| Key                                | Default | Limits                                                |
| ---------------------------------- | ------- | ----------------------------------------------------- |
| `model_call_seconds`               | 600     | One model call in `@logs` and `@agent` runs           |
| `shell_min_seconds`                | 600     | Lower shell timeouts are raised to this               |
| `shell_long_running_seconds`       | 900     | Installs and builds get at least this                 |
| `scheduled_command_seconds`        | 600     | A scheduled command run by the web process            |
| `scheduled_command_worker_seconds` | 120     | A scheduled command run by the queue worker           |
| `monitor_check_seconds`            | 120     | "Check now" on a monitor, when run in the web process |
| `film_job_seconds`                 | 3600    | One `@film` queue job                                 |
| `confirm_wait_seconds`             | 290     | Waiting for your yes or no                            |
| `secret_wait_seconds`              | 300     | Waiting for a sudo password                           |

`service.run_timeout_seconds` (600) caps a whole run, all model and tool calls together. Keep it below `dispatch.agent_timeout_seconds` in `tool_routing.yaml`, or the queue ends the run first.

## Model instructions

`user_context` in `config.yaml` points at a Markdown file (default `user_context.md`, gitignored; start from `user_context.example.md`). It holds the admin user's instructions and is appended to the system prompt of that user's runs. A `Name:` line is the first name on `GET /api/welcome`. The file is read when the prompt is built, so an edit shows up on the next run.

Other signed-in users do not get that file. Their instructions are stored on their account and edited on the Account page of the WebUI (`GET` / `PUT /api/auth/instructions`). An empty value sends nothing, and the greeting has no first name. Saving there never writes `user_context.md`.

Without a signed-in user, the file is used. While an admin impersonates someone, that user's text is used.

## Prompt refinement

Off by default. `prompt_refinement.enabled` in `config.yaml` rewrites the opening prompt for clarity before it runs. See [modes.md](modes.md#prompt-refinement-optional).

## See also

- [architecture.md](architecture.md#deployment-presets-light-vs-full): presets, and reusing Redis or Qdrant from the host.
- [SECURITY.md](SECURITY.md): API keys, tokens and command permissions.
