# AgentForge docs

New here? Read [architecture.md](architecture.md) first, then [configuration.md](configuration.md).

## Run it

- [architecture.md](architecture.md): the services, ports, deployment presets, where tools run, data stores and the SQLite migrations.
- [configuration.md](configuration.md): the config files, provider profiles, caps and your own model instructions.
- [local-domains.md](local-domains.md): deploying to another box behind Traefik, `deploy.env`, and the native worker on your own machine.
- [SECURITY.md](SECURITY.md): API keys and logins, tokens, sudo, SSRF guards, shell/SSH command permissions, and a checklist before you expose the stack.

## Use it

- [modes.md](modes.md): every `@mode`, the custom agents, and the playbooks behind `@discover`.
- [tools.md](tools.md): the built-in tools by category, what they need and which of them ask first.
- [connectors.md](connectors.md): linking Google (Gmail, Drive, BigQuery, YouTube), GitLab and GitHub accounts.
- [chunking/README.md](../chunking/README.md): preparing and indexing your data for RAG.

## Build on it

- [api.md](api.md): the REST API, the `/ws/chat` protocol and the Knowledge Database.
- [api-examples.md](api-examples.md): `curl` and `websocat` recipes, plus the `@mode` / `#source` / `--flag` syntax.
- [model-catalog.md](model-catalog.md): comparing models across providers.
- [plugin-authoring.md](plugin-authoring.md): your own tools, tool routing and the private overlay files.
- [markdown/README.md](../markdown/README.md): the prompts of skills, custom agents and playbooks.
- [development.md](development.md): tests, linting and migrations.
- [sandbox/README.md](../sandbox/README.md): driving the framework from a Python script.
