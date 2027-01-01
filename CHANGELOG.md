# Changelog

## Unreleased

- `neoize` is a plain command in the Bash tool after install.
- `neoize api` lets another plugin query the graph with JSON in and JSON out. See "For other plugins" in the README.
- Reloading the code graph saves and keeps the task records without the `wf` script. A failed query now stops the reload. It used to leave records out of the saved file without a word.
- An empty graph no longer overwrites the saved task records when the code graph is loaded.

## 0.17.1

- The hooks and `wf` ask the graph over HTTP, so a query takes milliseconds. Each one used to start a JVM, which could take longer than a hook is allowed on a busy machine. `cypher-shell` stays as the fallback.
- The operation reminder reports a slow graph as slow. It used to say the graph was not reachable.
- The health check in the compose template no longer starts a JVM every 10 seconds, which used most of a CPU core on an idle graph. An existing graph keeps its old check until you copy the new `test:` line into your `docker-compose.neo4j.yml` and run `docker compose up -d`.

## 0.17.0

- Resolve the product by walking up to the nearest `.neoize`, so `wf` works from any subdirectory of a multi-repo workspace.
- A review-kind criterion is satisfied by a passing cross-model review directly, with no hand-attached evidence.
- The dashboard shows an awaiting-owner state and records review and screenshot evidence kinds.
- The done gate re-checks the merge result, so two independently green branches cannot leave `main` red.
