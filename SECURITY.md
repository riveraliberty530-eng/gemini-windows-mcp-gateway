# Security Policy

## Reporting a vulnerability

Please do **not** open a public issue for security problems. Use GitHub's
"Report a vulnerability" (private security advisory) on this repository instead.
Include the version, your configuration (with secrets removed) and steps to reproduce.

## Scope and threat model

- The HTTP endpoint always requires a token. Anyone holding the token can use every enabled tool.
- `shell_exec` and `background_jobs` grant full control of the Windows account the gateway runs as.
  The workspace sandbox, the path blocklist and the destructive-command guard do not limit them.
  Reports that "the regex guard can be bypassed" are expected behaviour, not vulnerabilities.
- With only `workspace_fs` enabled, escaping the workspace root (including via symlinks, junctions,
  alternate data streams or path tricks) or reading a blocklisted file **is** a vulnerability.
- Leaking the token, absolute host paths or the SSH host through tool output is a vulnerability.
