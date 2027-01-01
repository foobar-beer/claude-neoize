# Changelog

## 0.18.2

- The skills, the messages of the CLI and the tools, the README and the `wrap.md` template name the commands as Claude Code registers them, for example `/neoize:neoize-wrap`. Many of them said `/neoize:wrap`, which Claude Code does not know.

## 0.18.1

- With a craftline that is too old or missing, a link to neoize's `scripts/wf` now prints every command you need, in order. The marketplace update was missing. Without it Claude Code said that the old craftline was already the latest version or installed the old one again.
- `neoize load-graph` no longer calls the records it saves task records. An older neoize could leave a session record in the graph of a user who never had a task. It is saved and kept as before.
- The `graph_down` tool, `neoize down --help`, the README and the compose template say that a wipe deletes the data of every product and that task records come back only from `wf backup`.

## 0.18.0

- **Breaking:** `wf`, the DONE gate, the `wf_*` tools, `/neoize:status` and the task messages at session start, stop and compaction moved to the craftline plugin. If you use them, install it with `claude plugin marketplace add foobar-beer/claude-craftline` and `claude plugin install craftline@craftline`. If you already have craftline, update both. The commands are in the README under "Updating". Your tasks stay in the graph and every `wf` command works as before. The status command is now `/craftline:status`.
- A link to neoize's `scripts/wf` still works once craftline is installed. Without craftline it exits with an error that says how to install it.
- If you use neoize only for lessons and the code graph there is nothing to do.
- `neoize` is a plain command in the Bash tool after install.
- `neoize api` lets another plugin query the graph with JSON in and JSON out. See "For other plugins" in the README.
- Reloading the code graph saves and keeps the task records, also when craftline is not installed. A failed query stops the reload before anything is deleted.
- An empty graph leaves the saved task records as they are when the code graph is loaded.

## 0.17.1

- The hooks and `wf` ask the graph over HTTP, so a query takes milliseconds. Each one used to start a JVM, which could take longer than a hook is allowed on a busy machine. `cypher-shell` stays as the fallback.
- The operation reminder reports a slow graph as slow. It used to say the graph was not reachable.
- The health check in the compose template no longer starts a JVM every 10 seconds, which used most of a CPU core on an idle graph. An existing graph keeps its old check until you copy the new `test:` line into your `docker-compose.neo4j.yml` and run `docker compose up -d`.

## 0.17.0

- Resolve the product by walking up to the nearest `.neoize`, so `wf` works from any subdirectory of a multi-repo workspace.
- A review-kind criterion is satisfied by a passing cross-model review directly, with no hand-attached evidence.
- The dashboard shows an awaiting-owner state and records review and screenshot evidence kinds.
- The done gate re-checks the merge result, so two independently green branches cannot leave `main` red.
