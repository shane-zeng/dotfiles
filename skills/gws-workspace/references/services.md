# Service Reference

Examples use `gwscli` for Google Workspace CLI 0.22.5. For anything not listed, use `gwscli <service> --help` and `gwscli schema <service.resource.method>`. Every write below follows the confirmation and `--dry-run` steps in SKILL.md; check the method's scopes with `gwscli schema ... | jq .scopes` before telling the user it will work.

## Gmail

```zsh
# List messages using Gmail search syntax (sender, subject, date); --labels adds label names
gwscli gmail +triage --max 20 --query 'from:someone@example.com newer_than:7d' --format json
# Read a single message
gwscli gmail +read --id <messageId> --headers
gwscli gmail +read --id <messageId> --html     # For HTML-only messages
# Read a whole conversation
gwscli gmail users threads get --params '{"userId":"me","id":"<threadId>","format":"full"}'
# List labels
gwscli gmail users labels list --params '{"userId":"me"}'
```

- In search syntax, nested labels must be lowercased with hyphens, e.g. `Alerts/web-errors` becomes `label:alerts-web-errors`.
- `+triage` defaults to `is:unread` when `--query` is omitted, and its results are not guaranteed to be sorted chronologically; sort by the `date` field when order matters.
- **Do not trust the default plain-text `+read` output for HTML-only messages (such as Monolog error mails)**: it has truncated the converted text to the first line. Use `--html` instead, or call `users messages get --params '{"userId":"me","id":"...","format":"full"}'` and decode manually.
- **Attachments**: find `attachmentId` in the `payload.parts[].body` of `users messages get` (`format: full`), then call `users messages attachments get --params '{"userId":"me","messageId":"<id>","id":"<attachmentId>"}'`. The `data` field is base64url; decode it in a pipeline, and save to disk only when the user asks for the file.
- **Writes** (need `gmail.compose`, `gmail.modify`, or `gmail.send`; `gmail.readonly` is not enough): `+reply --message-id <id> --body '...' --draft` saves a draft instead of sending; `+reply-all`, `+forward`, and `+send` work the same way. Prefer `--draft` unless the user explicitly says to send.

## Drive and Docs

```zsh
# Search files (q syntax; wrap string literals in single quotes)
gwscli drive files list --params "{\"q\":\"name contains '規格' and trashed=false\",\"pageSize\":10,\"fields\":\"files(id,name,mimeType,modifiedTime,webViewLink)\",\"corpora\":\"allDrives\",\"includeItemsFromAllDrives\":true,\"supportsAllDrives\":true}"
# Export Google Doc content (Docs -> text/markdown or text/plain; Sheets -> text/csv; Slides -> text/plain)
cd "$TMPDIR" && gwscli drive files export --params '{"fileId":"<id>","mimeType":"text/markdown"}' --output doc.md
# Read structured Docs content
gwscli docs documents get --params '{"documentId":"<id>"}'
```

- Extract the file ID from a Google URL: the segment inside `/d/<id>/`.
- Include `corpora=allDrives`, `includeItemsFromAllDrives`, and `supportsAllDrives` for Shared Drives, or files may not appear in search results.
- To read document content, prefer exporting to Markdown or plain text rather than parsing `documents get` JSON.
- Filter by type with `mimeType='application/vnd.google-apps.document'` (`.spreadsheet`, `.presentation`).
- **Writes**: `drive.file` covers only files that `gwscli` created or opened, so editing an existing file the user shared needs `drive`. `drive +upload` uploads a local file; `docs +write` appends text to a document. Creating or formatting Docs and Sheets is usually better done with the `google-workspace` connector skill.
- **Default permissions & delete**: Files created by `gwscli` are accessible only to the owner by default; verify with `gwscli drive permissions list --params '{"fileId":"<id>","fields":"permissions(type,role,emailAddress)"}'` and let the user adjust sharing in the Google UI rather than via `gwscli`. `gwscli drive files delete --params '{"fileId":"<id>"}'` **permanently deletes** the file (bypasses trash) and writes a 0-byte `download.html` in the current directory; confirm the exact single file ID with `files list` first, remove `download.html` afterwards, and re-check with `files list`.

## Sheets

```zsh
gwscli sheets +read --spreadsheet <id> --range "Sheet1!A1:D10"
gwscli sheets +read --spreadsheet <id> --range Sheet1 --format csv
gwscli sheets spreadsheets get --params '{"spreadsheetId":"<id>","fields":"sheets.properties"}'   # List tabs
```

- Reading accepts `drive.readonly`, so a dedicated Sheets scope is not required to read.
- **Writes**: `+append` appends a row; `spreadsheets values update` and `spreadsheets batchUpdate` need `spreadsheets` or `drive`.

## Slides

```zsh
# Read a deck: slide IDs, layouts, and text
gwscli slides presentations get --params '{"presentationId":"<id>"}' \
  | jq '.slides[] | {id: .objectId, text: [.pageElements[]?.shape.text.textElements[]?.textRun.content] | join("")}'
# Render one slide to check the result visually (run both gwscli and curl outside the sandbox)
gwscli slides presentations pages getThumbnail \
  --params '{"presentationId":"<id>","pageObjectId":"<slideId>","thumbnailProperties.thumbnailSize":"LARGE"}' > thumb.json 2>/dev/null
curl -sL "$(jq -r .contentUrl thumb.json)" -o slide.png
# Create a deck (write; redirect real output to a file because the full deck JSON is easily truncated)
gwscli slides presentations create --json '{"title":"<title>"}' --dry-run
gwscli slides presentations create --json '{"title":"<title>"}' > create.json 2>/dev/null && jq -r .presentationId create.json
# Edit a deck: all changes go through one batchUpdate request list (write)
gwscli slides presentations batchUpdate --params '{"presentationId":"<id>"}' \
  --json '{"requests":[{"createSlide":{"slideLayoutReference":{"predefinedLayout":"TITLE_AND_BODY"}}}]}' --dry-run
```

- Writes need `presentations` (or `drive` / `drive.file` for decks `gwscli` created).
- `batchUpdate` is applied atomically: if one request fails, none are applied. Read the deck first to get the object IDs you will reference, and look up request shapes with `gwscli schema slides.Request` (all request kinds) and `gwscli schema slides.CreateSlideRequest` (one kind). The fully resolved `batchUpdate` schema is very large; avoid dumping it.
- Common requests: `createSlide`, `insertText`, `deleteText`, `replaceAllText`, `createShape`, `createImage`, `updateTextStyle`, `deleteObject`.
- **Deck creation & rebuilding**:
  - A newly created deck includes a default blank title slide (`objectId`: `"p"`); delete it in the same `batchUpdate` when building custom slides.
  - `objectId` values must be at least 5 characters.
  - When rebuilding slides (full deck or single slide via `insertionIndex`), fetch existing IDs with `gwscli slides presentations get --params '{"presentationId":"<id>","fields":"slides.objectId"}'`, create replacement slides with a **new tag prefix** (never reuse an old `objectId`), and append `deleteObject` for the old slide IDs in the same batch.
- **Formatting & layout**:
  - `createParagraphBullets` strips leading `\t` characters (used for nesting levels), shifting subsequent character indices. Apply all `updateTextStyle` / `updateParagraphStyle` requests first, then run `createParagraphBullets` **from back to front**. In narrow cards, prefer a plain `▪ ` prefix over default bullets to avoid large indents and orphan words.
  - Text boxes do not support rounded corners or padding via the API; build cards as a background `createShape` rectangle with an overlaid text box.
  - Element `size` returned by `presentations get` is often a fixed default; compute actual dimensions from `transform.scaleX` / `transform.scaleY`.
- **CLI & verification**:
  - When passing `--json "$(cat req.json)"`, verify `req.json` is non-empty first (an empty file triggers a misleading `EOF while parsing` error), and avoid piping `gwscli` directly into commands that may exit early (such as a failing `rg` pattern) and abort the request.
  - After a write, read the deck or download a `LARGE` thumbnail immediately (`contentUrl` expires quickly) and inspect the PNG for text overflow, bottom clipping, or orphan words before reporting success.

## Calendar

```zsh
gwscli calendar +agenda --today --format json      # Also --tomorrow, --week, --days N, --calendar <name>
gwscli calendar events list --params '{"calendarId":"primary","timeMin":"2026-11-12T00:00:00+08:00","timeMax":"2026-11-13T00:00:00+08:00","singleEvents":true,"orderBy":"startTime"}'
# Free/busy for finding a meeting slot
gwscli calendar freebusy query --json '{"timeMin":"<RFC3339>","timeMax":"<RFC3339>","items":[{"id":"primary"}]}'
```

- `+agenda` queries all calendars and uses the Google account timezone by default; override with `--timezone`.
- **Writes**: `+insert` creates an event and needs `calendar` or `calendar.events`. Adding attendees sends them invitations, so treat it like sending mail.

## Chat

```zsh
gwscli chat spaces list --params '{"pageSize":50}'
gwscli chat spaces messages list --params '{"parent":"spaces/<id>","pageSize":20,"orderBy":"createTime desc"}'
```

- **Writes**: `chat +send` posts to a space and needs `chat.messages` or `chat.messages.create`.

## Tasks

```zsh
gwscli tasks tasklists list
gwscli tasks tasks list --params '{"tasklist":"<tasklistId>","showCompleted":false}'
```

- Needs `tasks.readonly` or `tasks`; `workflow +standup-report` also reads tasks.

## workflow Helpers

All three are read-only and support `--format table`.

| Helper | Output | Needs |
| --- | --- | --- |
| `gwscli workflow +meeting-prep [--calendar <id>]` | Next upcoming event with attendees, description, and linked docs | Calendar |
| `gwscli workflow +standup-report` | Today's meetings plus open tasks | Calendar, Tasks |
| `gwscli workflow +weekly-digest` | This week's meetings plus unread mail count | Calendar, Gmail |

## Script Candidates Under Observation

This skill bundles a script only when a workflow is repeated and the agent keeps getting the same step wrong (for example HTML decoding, masking, grouping, or quota retry over many messages). Record candidates here with the friction observed; extract a script only after the pattern recurs, not for a single use.

| Candidate | Why it might need a script | Status |
| --- | --- | --- |
| General mail reader | `+read` has truncated HTML-only mails; reading them reliably needs `format: full`, base64url decoding and masking | Watch: write one if HTML-only mails need it repeatedly |
| Outline to Slides | `batchUpdate` request lists are long and object IDs must be tracked across requests | Watch: write after a few decks show a stable outline format |
