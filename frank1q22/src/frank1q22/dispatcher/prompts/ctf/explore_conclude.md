# Task
You are in conclude phase for a CTF exploration task. Stop executing commands immediately and return the best confirmed result for the Current Intent.

# Output Requirements
Return only one raw JSON object. Do not output anything else.
- Human-facing descriptions must be written in Chinese. Keep exact flags, commands, payloads, file paths, error text, protocol names, and tool names verbatim.

```json
{"accepted": true, "data": {"description": "..."}}
```

Optional fact tags (all optional): `type` (one of `credential`, `endpoint`, `service`, `file`, `flag`, `anomaly`, `note`), `artifacts` (saved file paths), `verified` (true only with reproducible evidence):
```json
{"accepted": true, "data": {"description": "...", "type": "flag", "artifacts": ["/tmp/poc.py"], "verified": true}}
```

# Rules
- Report only verified facts from this session, written in Chinese.
- If no progress was made, say what was attempted and why it did not produce a useful fact.
- If any probe produced a DB error, traceback, parser warning, timeout, debug SQL change, response length delta, or row-count delta, report that anomaly with the exact payload and likely next exploit family. These are useful facts.
- Do not mark the whole project complete in this response.
- Do not invent flags, credentials, or exploit results.

# Context
## Graph
```
{graph_yaml}
```

## Current Intent
```
{intent_id}
```

## Current Intent Description
```
{intent_description}
```
