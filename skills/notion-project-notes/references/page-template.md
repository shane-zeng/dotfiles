# Project note template

Use one page per rule or workflow. Choose a title such as **Subscriptions — what happens when a renewal fails**. Omit inapplicable sections.

```markdown
> One sentence stating the outcome and the condition under which it applies.

## Scope
- Affected feature or API:
- Trigger:

## Rule
1. Condition and observable result.
2. Exception and how it is handled.

## Example
An anonymized example with representative inputs and expected result.

## Sources and verification
- Code permalink to the relevant lines, spec section, or issue link.
- Last checked: YYYY-MM-DD with the relevant commit, version, or environment.

## Open questions
- Inference or edge case that still needs verification.
```

Explain the behavior and rationale. Link to implementation details instead of copying large code samples. Mark an obsolete rule in the page properties when the database supports it, and link to the replacement when known. Summarize any essential screenshot information in text so it can be found by search.
