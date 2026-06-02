---
name: ctf-actions
description: Use for final CTF flag handling and optional platform submission when an operator provides a scoped submit endpoint.
---

## Rules

- Submit a flag only when it is already verified with high confidence.
- Use only the submit endpoint and token explicitly supplied in the task graph,
  hints, or environment.
- Record the exact command, response status, and response body in an artifact
  file before reporting success.
- If no submit endpoint is configured, report the verified flag and evidence
  without attempting submission.
- When a flag appears through a deterministic probe, preserve the exact request
  URL or command that produced it. Prefer a shortest reproducible path over a
  broad narrative.

## Optional environment convention

If all of these variables are present, they may be used for platform submission:

- `CTF_SUBMIT_URL`
- `CTF_SUBMIT_TOKEN`
- `CTF_CHALLENGE_CODE`

Example:

```bash
curl -sS -X POST "$CTF_SUBMIT_URL" \
  -H "Authorization: Bearer $CTF_SUBMIT_TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"code\":\"$CTF_CHALLENGE_CODE\",\"flag\":\"<flag>\"}"
```
