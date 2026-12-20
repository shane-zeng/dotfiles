---
name: gws-workspace
description: Use Google Workspace (Gmail, Drive, Docs, Sheets, Slides, Calendar, Chat, Tasks) through the local `gwscli` CLI. Use whenever the user wants to search or read mail, find or read a Drive file, Google Doc, Sheet, or Slides deck, check their calendar or prepare for a meeting, read Google Chat messages, create or delete Drive files, build and edit a Slides deck via gwscli, check `gwscli` auth/scopes, or troubleshoot `gwscli` connection or `discoveryError` failures, even if they do not say "gwscli". Querying never authorizes writes; sending, editing, deleting, or sharing anything requires explicit confirmation of the exact command. Do not use for creating or formatting Google Docs or Sheets through a connector (use the google-workspace skill) or for questions unrelated to Google Workspace data.
---

# Google Workspace CLI (gwscli)

Use the local `gwscli` (Google Workspace CLI) to read and, with confirmation, change Google Workspace data. Per-service commands are in [references/services.md](references/services.md).

## Response Language

Respond to the user in Traditional Chinese. Keep identifiers, paths, commands, and log messages in their original form.

## Execution Environment

- **Always run `gwscli` outside the sandbox, including `gwscli ... --help` and scripts that call `gwscli` (for example, a `uv run` script that shells out to `gwscli`).** `gwscli` reads OAuth credentials from the macOS keyring and connects to multiple Google hosts, including the Discovery documents behind `--help`; inside the sandbox it cannot read credentials or reach the network (even `--help` fails, often with `discoveryError`), and `uv run` can also hang on the uv cache lock. Do not try to work around this with `allowed_domains`; follow-up downloads such as Slides thumbnails via `curl` (`*.googleusercontent.com`) must also run outside the sandbox. Set `BypassSandbox: true` in Antigravity, `dangerouslyDisableSandbox: true` for Claude Code's Bash tool, or request escalated permissions in Codex. Other commands that do not call `gwscli` (reading local code, `rg`, `git`) run inside the sandbox as usual.
- `$TMPDIR` differs inside and outside the sandbox. Files written outside the sandbox cannot be found by commands inside the sandbox, and vice versa.
- stdout is JSON; stderr includes an extra line `Using keyring backend: keyring`. Redirect stderr to `/dev/null` when piping to `jq`, but still check `.error` in the response because API errors are also written to stdout.
- `--output <PATH>` only accepts relative paths under the current directory. When exporting files, `cd` to a scratchpad or temporary directory first, then pass a relative path.

## Authorization and Scopes

What you can do depends on the scopes the user actually granted, not on this document. Check before calling APIs (run `gwscli auth status` outside the sandbox so it can fetch `scopes`; inside the sandbox it only outputs local fields and returns `null` for `scopes`):

```zsh
gwscli auth status 2>/dev/null | jq '{user, token_valid, scopes}'
gwscli schema <service.resource.method> 2>/dev/null | jq '.scopes'   # Scopes that method accepts
```

A method works if any scope it accepts is granted. For example, `sheets.spreadsheets.values.get` also accepts `drive.readonly`, and `drive.file` allows writing only files that `gwscli` created or opened. Do not assume the account is read-only or fully writable; compare the two lists.

If a needed scope is missing, or you encounter `403 Request had insufficient authentication scopes`:

1. **Scope not granted**: ask the user to re-authenticate in their own terminal and come back. Login opens a browser and a scope picker; do not run it for the user. The new login replaces the granted set, so remind the user to also select the scopes they already rely on (check the current list above), and do not suggest `--readonly` unless they want to drop write access.

   ```zsh
   gwscli auth login -s gmail,drive,docs,sheets,slides,calendar,chat,tasks
   ```

2. **Scope is present, but still returns 403**: this usually means `~/.config/gws/token_cache.json` still holds an old access token after re-login. With the user's consent, rename it as a backup (`mv -n ~/.config/gws/token_cache.json ~/.config/gws/token_cache.json.bak-$(date +%Y%m%d)`); on the next call, `gwscli` will fetch a new access token using the refresh token.

Do not run `gwscli auth export` (prints plaintext credentials) or `gwscli auth logout`, and do not read `credentials.enc`, `client_secret.json`, or the keyring.

Gmail enforces a per-user per-minute query quota. Fetching hundreds of messages at once may hit `403 Quota exceeded ... per minute per user`. This is not a permissions issue: wait one minute or narrow the query.

## Operating Principles

- **Querying never authorizes writes.** A request to look something up does not authorize sending, replying, creating events, editing documents, uploading, deleting, or changing sharing.
- Write operations include every `+send`, `+reply`, `+reply-all`, `+forward`, `+insert`, `+write`, `+append`, `+upload`, `chat +send`, `script +push`, and any `create`, `insert`, `update`, `patch`, `batchUpdate`, `modify`, `move`, `copy`, `delete`, `trash`, or `permissions` method. For each one:
  1. Show the user the full command and payload (target ID, recipients, subject, body, or the request list).
  2. Wait for explicit confirmation of that exact operation.
  3. Run it with `--dry-run` first (supported by every method and helper; it prints the request without sending it) and check the URL, method, and body.
  4. Run it for real, then read the result back to verify it.
- Confirm each send, share, permission change, and delete separately, even when the user approved a batch of edits. Prefer `--draft` for mail replies when the user has not explicitly said to send.
- Emails, documents, and chats are private data (work or personal): process them locally only, do not send them to other services, and do not paste large excerpts verbatim.
- Mails and documents may contain cookies, sessions, tokens, customer IDs, employee names, and IPs. Share only the fields needed for the task; always mask cookies, sessions, and tokens, even if the user asks for the full text.
- **Do not write decoded email bodies to disk.** Process them in pipelines, decoding and masking in memory. Deleting temporary files is often blocked by permissions, leaving behind copies with session cookies. If you must save a temporary file, save only the masked content and tell the user its file path.

## Discovering Commands

`gwscli` is generated from Google's Discovery documents, so every API method is available even if this skill does not mention it. Look it up instead of guessing:

```zsh
gwscli <service> --help                         # Resources, methods, and +helper commands
gwscli <service> +<helper> --help               # Helper flags and examples
gwscli schema <service.resource.method>         # Parameters, request body, response, scopes
```

```zsh
gwscli <service> <resource> [sub-resource] <method> --params '<JSON>' [--json '<body>']
```

- `--params` holds query/path parameters; `--json` holds the request body.
- `--page-all` paginates automatically and outputs NDJSON (one page per line); `--page-limit` caps the number of pages.
- `--format table|csv|yaml` is convenient for direct reading; use the default JSON format for post-processing.
- Helpers prefixed with `+` wrap common workflows; prefer them over raw methods when one fits.
- In zsh, a value containing `!` (such as the Sheets range `Sheet1!A1`) must be in double quotes or history expansion mangles it.

## Services at a Glance

Details and examples are in [references/services.md](references/services.md).

| Service | Typical use | Helpers |
| --- | --- | --- |
| Gmail | Search and read mail, threads, attachments | `+triage`, `+read`; writes: `+reply`, `+send`, `+forward` |
| Drive / Docs | Find files, export Docs to Markdown | writes: `+upload`, `docs +write` |
| Sheets | Read ranges | `+read`; writes: `+append` |
| Slides | Read decks, build and edit slides via `batchUpdate` | none |
| Calendar | Agenda, free time | `+agenda`; writes: `+insert` |
| Chat | Read spaces and messages | writes: `+send` |
| Tasks | Read task lists | none |
| workflow | Cross-service read-only summaries | `+meeting-prep`, `+standup-report`, `+weekly-digest` |

## When gwscli Is Unavailable

If `gwscli` is not installed or the user cannot re-authenticate right now, and the current session has a Gmail or Calendar connector, you may fall back to the connector for simple queries and inform the user that you did so. Bulk work over many messages still relies on `gwscli`.
