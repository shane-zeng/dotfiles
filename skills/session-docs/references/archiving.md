# Archiving session documents

Archiving is a judgment call and changes file locations, so **only run `archive ... --yes` after the user has
confirmed that specific document**.

## Procedure

1. Run `archive-candidates` to propose. Candidates are suggestions with a confidence label, not decisions.
2. Archive only these cases:
   - The document was **superseded or merged** into a newer one.
   - It is a **derived artifact** whose content already lives in a main document (for example a save script).
   - It is a **fragment** already folded into a main document.
3. Archiving a main document moves its topic folder with it (children are recorded by relative path in the
   manifest); a child can also be archived on its own. Archive a finished topic as a whole, after the user
   confirms.
4. Do **not** archive because of age or because a document says "done". Old research and design decisions stay
   useful.
5. Run `archive REF --reason "..." [--superseded-by REF2]` without `--yes` first and show the preview. It lists
   other documents that mention the file name; those links break after the move. `--update-links` rewrites only
   absolute references under the configured session directory and legacy `docs/sessions/<name>` links.
   Then ask for confirmation and run again with `--yes`.
6. Every archive needs a reason, recorded in `_archive/manifest.json`.
