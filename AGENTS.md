# Personal Dotfiles Repository Instructions

- This repository manages personal dotfiles.
- global-AGENTS.md contains shared personal instructions. codex-global-AGENTS.md and agy-global-AGENTS.md read it directly from the installed agent configuration directories.
- This repository root AGENTS.md applies to work in this repository. Keep claude/CLAUDE.md at its existing path and unchanged.
- install-instructions.sh deploys Codex, agy, and Claude Code instruction links, Claude’s commit command, and the session-docs, general-code-review, pr-review-judge, gws-workspace, and notion-project-notes skills under ~/.agents/skills and ~/.gemini/config/skills.
- claude/settings.json.example and agy/settings.json.example are public defaults copied only when the corresponding user settings file is absent.
- codex/agents/ contains the personal Codex subagents installed as regular TOML files. codex/config.toml.example is a snippet for the user’s Codex config.
- global-git-commit-instructions.md contains shared commit rules. Codex and agy read it through their global entry points. claude/commands/commit.md is the Claude command entry point symlink to the same guide.
- Never add private keys, tokens, or machine-specific authentication data to this repository.

## Skills

- Write each skill's `SKILL.md` and `references/` in English, and include a concise, no-fluff Traditional Chinese `README.md` in every skill directory.
- When adding a skill, add it to the skill lists in install-instructions.sh (install and check) and doctor.sh, and update the deployed-skills sentence above.
- Some skills are also maintained in a private work repository. Keep the copy here as the generic core: configuration comes from environment variables or local files, and examples use placeholders such as `ABC-1234` or `example-web`.
- This repository is public. Before committing a skill, scan the diff, test fixtures, and the commit message for employer-specific content: company or internal domains, internal repository and project names, issue keys from real trackers, internal hosts, and machine-specific paths. Commit messages describe the change itself, not where it came from.
