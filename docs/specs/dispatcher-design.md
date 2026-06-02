# Dispatcher Design

The dispatcher is the only component that schedules worker execution and writes
worker results back to the graph protocol.

## Task Types

- `bootstrap`: initial direct solve attempt for a new challenge.
- `reason`: graph-level planning step that checks completion or proposes new
  intents.
- `explore`: execution step for one selected intent.

## CTF Defaults

- Prompt group: `ctf`
- Worker backend: Codex by default
- Worker environment: loaded from `.env` through `dispatch.yaml`
- Project container: one container per project id

## Safety Boundary

The dispatcher does not decide external authorization. It assumes each project
origin and hint describes an authorized CTF scope and passes that scope to the
worker prompts. Workers must keep all exploration inside that scope.

## Result Contract

Workers return raw JSON. The dispatcher validates it before writing:

- completion writes a terminal intent to `goal`
- exploration writes a new fact
- planning writes one or more new intents, or no-op

Malformed JSON, policy refusal, failed health checks, and command failures are
logged and do not mutate the graph.
