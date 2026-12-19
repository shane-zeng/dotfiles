---
name: notion-project-notes
description: Look up, draft, update, or migrate durable project rules and system behavior in a configured Notion notes database. Use when the user asks to record or verify a feature rule, workflow, or decision in Notion, or to organize existing notes into that database.
---

# Notion project notes

Capture one durable rule or workflow per page with enough evidence to verify it later. For session summaries and handoffs, use `session-docs`.

## Resolve the destination

- Prefer the Notion page or database the user identifies for this request. For an unqualified lookup or write, use `NOTION_PROJECT_NOTES_DATABASE` (a database URL or ID), or the destination in the user's local agent instructions. Ask for the database when none is configured and a live operation is required. A draft can be prepared offline.
- Verify the active workspace and the target's identity with the available Notion tool. Use the authenticated Notion connector if it supports the operation or the official [Notion CLI](https://developers.notion.com/cli/get-started/overview) (`ntn`). If the account or target differs from the user's intended destination, resolve the mismatch before proceeding.
- Retrieve the database and inspect its data sources. If it has multiple sources, use the one the user identified or confirm which to use. Read its actual property schema before filtering or writing. For a new database, see [database setup](references/database-setup.md).
- For CLI operations, check the installed command's help and the relevant official endpoint documentation. Use a bounded timeout and disconnect stdin for scripted requests that pass their payload separately.

## Look up notes

Query the chosen data source using its title, project, issue, status, or tag properties as applicable. Paginate within the chosen source when necessary to establish whether a matching page exists. Notion search matches titles. For content-only terms, narrow candidates by title or metadata and read those pages.

Report matching page titles, stable links, and verification dates when present. Flag obsolete or unverified rules and cross-check against current sources when the answer depends on them. Omit temporary signed attachment URLs from replies, copied notes, and diagnostic output.

## Record or update a rule

1. Verify the rule against code, specs, issue records, or user confirmation. Mark gaps and inferences as open questions. Use [the note template](references/page-template.md) and anonymize examples.
2. Look for an existing page on the same rule before creating one. Update a clear match. Resolve ambiguous matches before writing.
3. Show the intended destination, title, properties, and proposed text or section edits for review. Carry out the write when the user has authorized the destination and content.
4. For an update, read the current page again and use the smallest supported edit. Preserve existing blocks, embeds, and child pages. If the relevant content changed after review, reconcile it with the user before proceeding. Leave destructive Markdown replacement options disabled.
5. Re-read after the write to confirm title, parent, properties, and edited content. If a create request has an uncertain result, look for the intended page before retrying. Return the verified page link.

## Migrate existing pages

1. Inventory the user-specified source pages read-only. Show a mapping of page, destination, proposed properties, and move or copy method. Flag media, child pages, and notes with multiple topics.
2. Act on the moves or copies the user approves. To preserve rich blocks, prefer [moving the original page](https://developers.notion.com/reference/move-page) into the chosen data source. If a move could add properties to the destination schema, use the option to omit unmatched properties when supported, or review the schema change with the user first.
3. After a move, re-read the original page by ID. If it is already at the destination, continue with any pending approved property edits. After an uncertain response, retry the move only if the page still has the expected source parent. If the parent is unexpected or cannot be verified, report the state and stop.
4. For an approved plain-text copy or split, retain the originals. Keep content reshaping separate from moving a page. Never trash a source page as part of migration.
