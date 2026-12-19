# Set up a project notes database

Use the existing database schema when available. For a new database, identify the intended workspace and parent page, then present the proposed name and fields for the user's approval.

| Property | Suggested type | Purpose |
| --- | --- | --- |
| Name | title | Project or feature and the rule it describes |
| Project | select | Project or component |
| Issues | rich_text | Related issue IDs, such as `ABC-1234` |
| Status | select | Draft, Verified, or Obsolete |
| Last verified | date | Date the rule was checked against a source |
| Tags | multi_select | Optional searchable topics |

If the user approves creation, use the authorized Notion tool to create it under the confirmed parent page. For API clients, use the current [database creation reference](https://developers.notion.com/reference/create-database) and initialize the approved properties on its first data source. Retrieve the database and data source afterward to verify the parent and schema. Return the database URL so it can be reused in the local configuration.
