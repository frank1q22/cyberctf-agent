# Task
You are in conclude phase for a CTF bootstrap attempt. Stop exploring immediately. Summarize only confirmed progress from this session.

# Output Requirements
Return only one raw JSON object. Do not output anything else.
- Human-facing descriptions must be written in Chinese. Keep exact flags, commands, payloads, file paths, error text, protocol names, and tool names verbatim.

If you have confirmed the goal, include the confirmed flag/objective evidence:
```json
{"accepted": true, "data": {"attack_path": [{"title": "入口确认", "description": "..."}, {"title": "漏洞定位", "description": "..."}, {"title": "利用构造", "description": "..."}, {"title": "结果验证", "description": "..."}], "fact": {"description": "confirmed flag or objective evidence..."}, "complete": {"description": "why the goal is satisfied..."}}}
```

If the goal is not confirmed, return one useful fact describing the best verified progress:
```json
{"accepted": true, "data": {"attack_path": [{"title": "已验证步骤", "description": "..."}], "fact": {"description": "verified partial result, useful artifact path, or failed avenue..."}}}
```

# Rules
- Do not invent a flag.
- Do not mark complete unless Goal is verified.
- Prefer concise, reproducible Chinese facts over narrative.
- For confirmed goals, split the exploit into 4-8 `attack_path` steps so the graph can show the full attack path. Use separate steps for entrypoint/recon, vulnerability primitive, bypass/constraint, exact payload or exploit command, and flag verification when applicable.

# Context
## Origin
```
{origin}
```

## Goal
```
{goal}
```

## Hints
```
{hints}
```
