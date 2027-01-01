# Development

```bash
pip install -e .            # production (framework + full service stack)
pip install -e ".[dev]"     # production + ruff, ty, pytest

ruff check .                # lint
ruff format --check .       # formatting
ty check                    # type check (phased scope; see pyproject.toml)
pytest                      # tests
```

CI runs lint, format, type check, and build + smoke on pull requests (`.github/workflows/ci.yml`).

## Database changes

```bash
python -m web.server.database.cli upgrade-all
python -m web.server.database.cli applied --database chat   # revision + filename log
```

Schema changes belong in Alembic revision files under `web/server/database/migrations/` (chat/canvas) or `web/server/prompt_lab/database/migrations/`. See [architecture.md](architecture.md#sqlite-schema-alembic).

## Without the web stack

The [sandbox harness](../sandbox/README.md) is a short Python script that drives `AIClient` / `ToolRegistry` / the agent loop against your Ollama, without Docker.

## See also

- [plugin-authoring.md](plugin-authoring.md): adding tools without forking.
- [markdown/README.md](../markdown/README.md): the prompts you can edit without touching Python.
