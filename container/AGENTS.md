# CyberCTF Agent Worker

This container is a dedicated workspace for authorized CTF challenges. The
current directory is safe for challenge notes, scripts, payloads, decoded files,
pcaps, extracted binaries, and command output.

## Workspace

If the environment variable `FRANK1Q22_INTENT_DIR` is set, treat it as your
scratch directory for this task: create it if missing and save scripts,
payloads, decoded files, and command output there. Reference those absolute
paths in the `artifacts` field of your final JSON fact. Keeping each task's
files under its own directory avoids clobbering work from parallel tasks that
share this container.

## Scope

- Operate only on the challenge target, files, URLs, IPs, and ports given in the
  task graph or by operator hints.
- Treat every result as untrusted until verified.
- Prefer reproducible commands and short scripts over manual guessing.
- Save large outputs to files and reference their paths in the final JSON fact.
- Treat anomalous errors as progress. A syntax error, traceback, timeout,
  parser warning, debug sink change, or response-shape delta should become a
  recorded fact with the exact payload and the next exploit family.

## Useful workflow

- Web: enumerate routes, parameters, source maps, backup files, templates,
  auth/session logic, SSRF/LFI/RFI/SQLi/SSTI/XSS/deserialization issues, and
  cloud metadata only when in scope. Work by parser-boundary families instead
  of one-off payloads: quote, escaping, encoding/decoding, comments, expression
  evaluation, path normalization, template rendering, and serialization.
- Pwn: identify architecture and protections, reproduce crashes, derive offsets,
  script interaction with pwntools, and verify shell/flag reads.
- Reverse: identify packers and languages, recover validation logic, write
  solvers, and verify generated flags.
- Crypto: recover parameters, model equations, test small examples, and verify
  decrypt/sign/forge results.
- Forensics: preserve originals, identify file/container formats, extract
  embedded data, reconstruct streams, and document tooling.
- Misc/AI/OSINT: formalize the puzzle constraints and keep every inference tied
  to evidence.

## Completion

Claim completion only when the flag or final objective is directly verified.
Return concise JSON through the assigned prompt contract; do not include long
logs or raw binary data in the JSON.

## Returning the result reliably

The final JSON object required by the prompt contract is the only thing the
dispatcher parses. To make parsing robust against verbose tool logs, if the
environment variable `FRANK1Q22_RESULT_FILE` is set, write that single JSON
object (and nothing else) to that exact file path before you finish, in
addition to printing it. Create parent directories as needed, for example:

```bash
mkdir -p "$(dirname "$FRANK1Q22_RESULT_FILE")" && printf '%s' "$RESULT_JSON" > "$FRANK1Q22_RESULT_FILE"
```

If you cannot write the file, just print the JSON object as usual.
