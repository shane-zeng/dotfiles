#!/usr/bin/env python3
"""Tests for session_docs.py. Run with: uv run --no-project python -m unittest discover -s <skill-dir>/scripts"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import session_docs as sd  # noqa: E402

DOC_PR = """# PR 4321 主題切換：PR 切分方式討論

- 日期：2026-11-19
- PR：[example-org/example-repo#4321](https://github.com/example-org/example-repo/pull/4321)「feat」
- Jira：DEMO-12345「新增主題切換」
- Codex chat：12345678-1234-4abc-8abc-123456789abc

## 結論

PR0 是資料層 PR。

```
## 這行在 code fence 內，不是標題
```

## 建議

- 先補呼叫端。

### 細節

細節內容。

## 結論

第二個同名章節。
"""

DOC_EXPORT = """# DEMO-23456 匯出預覽驗收流程

- 日期：2026-11-18
- 目的：驗收範疇的具體流程
- 狀態：進行中
- 說明：只有要查細節時才讀
- 主文件：2026-11-18-main.md

## 進度

表格。
"""

DOC_OLD_PLAN = "# 舊的實作計畫\n\n- 日期：2026-04-23\n\n## 內容\n\n舊內容。\n"
DOC_NEW_PLAN = "# 新的實作計畫\n\n- 日期：2026-10-02\n\n已取代舊版 `2026-04-23-impl-plan.md`。\n\n## 內容\n\n新內容。\n"


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = sd.main(list(argv))
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 2
    return code, out.getvalue(), err.getvalue()


class SessionDocsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state = self.root / ".test-state"
        self.addCleanup(self._tmp.cleanup)
        state_patch = patch.dict(os.environ, {sd.ENV_STATE_DIR: str(self.state)})
        state_patch.start()
        self.addCleanup(state_patch.stop)
        self.write("2026-11-19-pr4321-theme-toggle-split.md", DOC_PR)
        self.write("2026-11-18-DEMO-23456-export-preview-flows.md", DOC_EXPORT)
        self.write("2026-04-23-impl-plan.md", DOC_OLD_PLAN)
        self.write("2026-10-02-impl-plan-v2.md", DOC_NEW_PLAN)
        self.write("undated-note.md", "# 沒有日期的筆記\n\n只是一句摘要。\n\n## 內容\n\n深處才提到 DEMO-99999 與 unique-needle。\n")

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def cli(self, *argv):
        return run_cli("--dir", str(self.root), *argv)

    def test_cli_uses_session_dir_environment_and_prefers_explicit_dir(self):
        env_dir = self.root / "configured-sessions"
        env_dir.mkdir()
        with patch.dict(os.environ, {sd.ENV_DIR: str(env_dir)}):
            self.assertEqual(self.cli("build")[0], 0)
            self.assertTrue((self.root / sd.INDEX_NAME).is_file())
            self.assertFalse((env_dir / sd.INDEX_NAME).exists())
            self.assertEqual(run_cli("build")[0], 0)
            self.assertTrue((env_dir / sd.INDEX_NAME).is_file())

    def test_cli_explains_how_to_configure_a_missing_session_dir(self):
        with patch.dict(os.environ):
            os.environ.pop(sd.ENV_DIR, None)
            code, _, err = run_cli("build")
        self.assertEqual(code, 2)
        self.assertIn(f"use --dir or set {sd.ENV_DIR}", err)

    # ---- parsing
    def test_parse_extracts_identifiers_and_headings(self):
        doc = sd.parse_text("2026-11-19-pr4321-theme-toggle-split.md", DOC_PR)
        self.assertEqual(doc["date"], "2026-11-19")
        self.assertEqual(doc["jira"], ["DEMO-12345"])
        self.assertEqual(doc["prs"], [{"number": 4321, "repo": "example-org/example-repo"}])
        self.assertIn("example-repo", doc["repos"])
        self.assertEqual(doc["chat_ids"], ["12345678-1234-4abc-8abc-123456789abc"])
        titles = [h["title"] for h in doc["headings"]]
        self.assertNotIn("這行在 code fence 內，不是標題", titles)
        self.assertEqual(titles.count("結論"), 2)

    def test_repos_are_extracted_from_pr_urls_and_refs_without_prefixes(self):
        self.write("repo-refs.md", "# Repositories\n\n"
                   "- PR: https://github.com/example-org/Weather-Dashboard/pull/2345\n"
                   "- PR: sample-org/recipe-library#2345\n"
                   "- Repo: ignored-name\n")
        with patch.dict(os.environ, {sd.ENV_REPO_PREFIXES: ""}):
            for query in ("weather-dashboard", "recipe-library"):
                code, out, _ = self.cli("find", query, "--json")
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(out)["results"][0]["match"], ["repo"])
        index = sd.load_index(self.root)
        doc = next(d for d in index["docs"] if d["name"] == "repo-refs.md")
        self.assertEqual(doc["repos"], ["recipe-library", "weather-dashboard"])

    def test_jira_blocklist_ignores_sha_and_iso(self):
        self.assertEqual(sd.jira_keys("SHA-256 and ISO-8601 but DEMO-23456"), ["DEMO-23456"])

    def test_header_date_used_when_filename_has_none(self):
        doc = sd.parse_text("note.md", "# t\n\n- 日期：2026-03-01\n")
        self.assertEqual((doc["date"], doc["date_source"]), ("2026-03-01", "header"))

    # ---- index
    def test_build_writes_index_and_is_idempotent(self):
        self.assertEqual(self.cli("build")[0], 0)
        first = (self.root / sd.INDEX_NAME).read_text(encoding="utf-8")
        self.assertEqual(self.cli("build")[0], 0)
        self.assertEqual(first, (self.root / sd.INDEX_NAME).read_text(encoding="utf-8"))
        names = [d["name"] for d in json.loads(first)["docs"]]
        self.assertEqual(len(names), 5)
        self.assertNotIn(sd.INDEX_NAME, names)

    def test_index_refreshes_after_edit(self):
        self.cli("build")
        self.write("2026-11-18-DEMO-23456-export-preview-flows.md", DOC_EXPORT + "\n## 新章節\n")
        code, out, _ = self.cli("outline", "2026-11-18-DEMO-23456-export-preview-flows.md")
        self.assertEqual(code, 0)
        self.assertIn("新章節", out)

    def test_index_refreshes_legacy_entries_and_after_prefix_changes(self):
        self.write("repo-names.md", "# Repositories\n\n- Repo: Sample-UI, Demo-API, ignored-name\n")
        index_path = self.root / sd.INDEX_NAME
        with patch.dict(os.environ, {sd.ENV_REPO_PREFIXES: ""}):
            self.assertEqual(self.cli("build")[0], 0)
        legacy_index = sd.load_index(self.root)
        legacy_index["version"] = 1
        del legacy_index["repo_prefixes"]
        index_path.write_text(json.dumps(legacy_index), encoding="utf-8")

        for config, expected in (
            (" Sample, DEMO, sample, ", ["demo-api", "sample-ui"]),
            ("demo", ["demo-api"]),
            ("", []),
        ):
            with self.subTest(config=config), patch.dict(os.environ, {sd.ENV_REPO_PREFIXES: config}):
                self.assertEqual(self.cli("build")[0], 0)
                index = sd.load_index(self.root)
                doc = next(d for d in index["docs"] if d["name"] == "repo-names.md")
                self.assertEqual(doc["repos"], expected)

    def test_repo_prefixes_come_from_config_file_unless_environment_is_set(self):
        self.write("repo-names.md", "# Repositories\n\n- Repo: Sample-UI, Demo-API, ignored-name\n")
        (self.root / sd.CONFIG_NAME).write_text(json.dumps({"repo_prefixes": ["Sample", " demo "]}), encoding="utf-8")

        def repos():
            self.assertEqual(self.cli("build")[0], 0)
            return next(d for d in sd.load_index(self.root)["docs"] if d["name"] == "repo-names.md")["repos"]

        with patch.dict(os.environ):
            os.environ.pop(sd.ENV_REPO_PREFIXES, None)
            self.assertEqual(repos(), ["demo-api", "sample-ui"])
            self.assertEqual(sd.load_index(self.root)["repo_prefixes"], ["demo", "sample"])
        for env, expected in (("demo", ["demo-api"]), ("", [])):
            with self.subTest(env=env), patch.dict(os.environ, {sd.ENV_REPO_PREFIXES: env}):
                self.assertEqual(repos(), expected)

    def test_malformed_config_file_is_an_error(self):
        for content in ("{not json", json.dumps({"repo_prefixes": "demo"}), json.dumps(["demo"])):
            (self.root / sd.CONFIG_NAME).write_text(content, encoding="utf-8")
            with self.subTest(content=content), patch.dict(os.environ):
                os.environ.pop(sd.ENV_REPO_PREFIXES, None)
                code, _, err = self.cli("build")
                self.assertEqual(code, 2)
                self.assertIn(sd.CONFIG_NAME, err)

    def test_config_file_cannot_be_archived(self):
        (self.root / sd.CONFIG_NAME).write_text(json.dumps({"repo_prefixes": []}), encoding="utf-8")
        code, _, err = self.cli("archive", sd.CONFIG_NAME, "--reason", "x")
        self.assertEqual(code, 2)
        self.assertIn("不可封存", err)

    # ---- find
    def test_find_by_jira_variants(self):
        for query in ("DEMO-23456", "demo23456", "demo 23456", "23456"):
            code, out, _ = self.cli("find", query)
            self.assertEqual(code, 0, query)
            self.assertIn("export-preview-flows", out.splitlines()[1], query)

    def test_find_shows_size_note_and_parent(self):
        code, out, _ = self.cli("find", "DEMO-23456")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"export-preview-flows\.md  \(\d+(\.\d)? (KB|B)\)")
        self.assertIn("說明: 只有要查細節時才讀", out)
        self.assertIn("主文件: 2026-11-18-main.md", out)

    def test_find_by_pr_variants(self):
        for query in ("pr4321", "PR 4321", "#4321", "pr-4321"):
            code, out, _ = self.cli("find", query)
            self.assertEqual(code, 0, query)
            self.assertIn("theme-toggle-split", out, query)

    def test_find_by_chinese_title_and_alias(self):
        self.write(sd.ALIASES_NAME, json.dumps({"*export-preview*": ["預覽驗收"]}, ensure_ascii=False))
        self.assertIn("theme-toggle-split", self.cli("find", "主題切換")[1])
        self.assertIn("export-preview-flows", self.cli("find", "預覽驗收")[1])

    def test_find_by_date_and_chat_id(self):
        self.assertIn("export-preview-flows", self.cli("find", "2026-11-18")[1])
        self.assertIn("theme-toggle-split", self.cli("find", "12345678-1234-4abc-8abc-123456789abc")[1])

    def test_find_falls_back_to_body(self):
        code, out, _ = self.cli("find", "unique-needle")
        self.assertEqual(code, 0)
        self.assertIn("undated-note", out)
        self.assertIn("body", out)

    def test_find_not_found(self):
        self.assertEqual(self.cli("find", "完全不存在的字串xyz")[0], 1)

    def test_undated_document_gets_a_date(self):
        self.cli("build")
        docs = {d["name"]: d for d in json.loads((self.root / sd.INDEX_NAME).read_text(encoding="utf-8"))["docs"]}
        self.assertTrue(docs["undated-note.md"]["date"])

    # ---- outline / read
    def test_outline_ranges(self):
        code, out, _ = self.cli("outline", "pr4321")
        self.assertEqual(code, 0)
        self.assertIn("## 結論", out)
        self.assertIn("### 細節", out)

    def test_read_section_stops_at_same_level_heading(self):
        code, out, _ = self.cli("read", "pr4321", "--section", "建議")
        self.assertEqual(code, 0)
        self.assertIn("先補呼叫端", out)
        self.assertIn("細節內容", out)  # subsection belongs to the section
        self.assertNotIn("第二個同名章節", out)

    def test_read_ambiguous_section_requires_choice(self):
        code, _, err = self.cli("read", "pr4321", "--section", "結論")
        self.assertEqual(code, 3)
        self.assertIn("2 個章節", err)
        code, out, _ = self.cli("read", "pr4321", "--section", "結論", "--first")
        self.assertEqual(code, 0)
        self.assertIn("PR0 是資料層 PR", out)
        self.assertNotIn("第二個同名章節", out)
        code, out, _ = self.cli("read", "pr4321", "--section", "結論", "--all")
        self.assertIn("第二個同名章節", out)

    def test_read_lines_and_truncation(self):
        code, out, _ = self.cli("read", "pr4321", "--lines", "1-3")
        self.assertEqual(code, 0)
        self.assertIn("PR 4321", out)
        code, out, _ = self.cli("read", "pr4321", "--max-chars", "20")
        self.assertIn("已截斷", out)

    def test_ambiguous_reference_exit_code(self):
        self.write("2026-11-20-impl-plan-copy.md", "# 實作計畫 impl plan\n\n- 日期：2026-11-20\n")
        code, _, err = self.cli("outline", "impl-plan")
        self.assertEqual(code, 3)
        self.assertIn("多份文件符合", err)

    # ---- archive
    def test_archived_documents_are_hidden_until_needed(self):
        self.write("_archive/2026-04-01-old-thing.md", "# 古老的設計\n\n- 日期：2026-04-01\n")
        self.cli("build")
        code, out, _ = self.cli("find", "古老的設計")
        self.assertEqual(code, 0)
        self.assertIn("來自封存", out)
        self.assertIn("[archived]", out)
        code, out, _ = self.cli("find", "export")
        self.assertNotIn("old-thing", out)
        self.assertEqual(self.cli("find", "古老的設計", "--include-archived")[0], 0)
        self.assertEqual(self.cli("find", "export", "--archived-only")[0], 1)

    def test_manifest_reason_is_shown(self):
        self.write("_archive/2026-04-01-old-thing.md", "# 古老的設計\n")
        sd.save_manifest(self.root, {"2026-04-01-old-thing.md": {"reason": "已併入新文件", "superseded_by": "x.md"}})
        out = self.cli("find", "古老的設計", "--archived-only")[1]
        self.assertIn("已併入新文件", out)

    def test_archive_dry_run_changes_nothing(self):
        code, out, _ = self.cli("archive", "2026-04-23-impl-plan.md", "--reason", "被取代")
        self.assertEqual(code, 0)
        self.assertIn("dry-run", out)
        self.assertTrue((self.root / "2026-04-23-impl-plan.md").exists())
        self.assertFalse((self.root / sd.ARCHIVE_DIR).exists())

    def test_archive_moves_file_records_manifest_and_updates_links(self):
        self.write("2026-11-21-ref.md",
                   "# 引用者\n\n參考 /x/docs/sessions/2026-04-23-impl-plan.md 與 2026-04-23-impl-plan.md。\n")
        code, out, _ = self.cli("archive", "2026-04-23-impl-plan.md", "--reason", "被 v2 取代",
                                "--superseded-by", "2026-10-02-impl-plan-v2.md", "--update-links", "--yes")
        self.assertEqual(code, 0, out)
        self.assertFalse((self.root / "2026-04-23-impl-plan.md").exists())
        self.assertTrue((self.root / "_archive" / "2026-04-23-impl-plan.md").exists())
        entry = sd.load_manifest(self.root)["2026-04-23-impl-plan.md"]
        self.assertEqual(entry["superseded_by"], "2026-10-02-impl-plan-v2.md")
        self.assertIn("docs/sessions/_archive/2026-04-23-impl-plan.md",
                      (self.root / "2026-11-21-ref.md").read_text(encoding="utf-8"))
        self.assertTrue(any(d["path"].startswith("_archive/") for d in
                            json.loads((self.root / sd.INDEX_NAME).read_text(encoding="utf-8"))["docs"]))

    def test_archive_refuses_overwrite_and_already_archived(self):
        self.write("_archive/2026-04-23-impl-plan.md", "# x\n")
        self.assertEqual(self.cli("archive", "2026-04-23-impl-plan.md", "--reason", "r", "--yes")[0], 2)
        self.assertEqual(self.cli("archive", "_archive/2026-04-23-impl-plan.md", "--reason", "r", "--yes")[0], 2)

    # ---- topic folders
    def write_topic(self):
        self.write("2026-12-01-promo.md", "# 升等報告\n\n- 日期：2026-12-01\n\n## 結論\n\n摘要。\n")
        self.write("2026-12-01-promo/list.md",
                   "# 升等報告 — 清單\n\n- 說明：查單號時才讀\n\n## 項目\n\n內容。\n")
        self.write("2026-12-01-promo/detail.md", "# 升等報告 — 細節\n\n## 項目\n\n內容。\n")
        self.write("stray-folder/x.md", "# 無主文件的資料夾\n")

    def test_topic_folder_children_are_indexed_with_parent(self):
        self.write_topic()
        paths = [d["path"] for d in sd.refresh(self.root)["docs"]]
        self.assertIn("2026-12-01-promo/list.md", paths)
        self.assertNotIn("stray-folder/x.md", paths)  # a folder without a main document is ignored
        _, out, _ = self.cli("find", "升等報告 清單")
        self.assertIn("主文件: 2026-12-01-promo.md", out)
        self.assertIn("說明: 查單號時才讀", out)
        _, out, _ = self.cli("find", "升等報告", "--limit", "3")
        self.assertIn("子文件 2 份", out)

    def test_read_child_by_name(self):
        self.write_topic()
        code, out, _ = self.cli("outline", "list.md")
        self.assertEqual(code, 0)
        self.assertIn("項目", out)

    def test_archive_main_document_moves_topic_folder(self):
        self.write_topic()
        self.write("2026-12-02-ref.md", "參考 docs/sessions/2026-12-01-promo/list.md\n")
        code, out, _ = self.cli("archive", "2026-12-01-promo.md", "--reason", "完成", "--update-links")
        self.assertEqual(code, 0)
        self.assertIn("子文件資料夾", out)
        self.assertTrue((self.root / "2026-12-01-promo.md").exists())
        code, out, _ = self.cli("archive", "2026-12-01-promo.md", "--reason", "完成", "--update-links", "--yes")
        self.assertEqual(code, 0, out)
        self.assertTrue((self.root / "_archive/2026-12-01-promo.md").exists())
        self.assertTrue((self.root / "_archive/2026-12-01-promo/list.md").exists())
        self.assertFalse((self.root / "2026-12-01-promo").exists())
        self.assertIn("docs/sessions/_archive/2026-12-01-promo/list.md",
                      (self.root / "2026-12-02-ref.md").read_text(encoding="utf-8"))
        self.assertEqual(sd.load_manifest(self.root)["2026-12-01-promo/list.md"]["reason"], "完成")
        self.assertEqual(self.cli("find", "升等報告 清單")[0], 0)  # falls back to the archive
        self.assertIn("[archived]", self.cli("find", "升等報告 清單", "--include-archived")[1])

    def test_archive_child_then_topic_preserves_separate_reasons(self):
        self.write_topic()
        self.write("other.md", "# Other\n")
        self.write("other/list.md", "# Other list\n")
        child = "2026-12-01-promo/list.md"
        candidates = json.loads(self.cli("archive-candidates", "--json")[1])
        self.assertFalse(any(c["path"].endswith("list.md") for c in candidates))
        self.assertEqual(self.cli("archive", child, "--reason", "merged", "--yes")[0], 0)
        self.assertEqual(self.cli("read", "_archive/" + child)[0], 0)
        self.assertEqual(self.cli("archive", "other.md", "--reason", "other", "--yes")[0], 0)
        self.assertEqual(self.cli("archive", "2026-12-01-promo.md", "--reason", "done", "--yes")[0], 0)
        docs = {d["path"]: d for d in sd.refresh(self.root)["docs"]}
        self.assertEqual(docs["_archive/" + child]["archive"]["reason"], "merged")
        self.assertEqual(docs["_archive/other/list.md"]["archive"]["reason"], "other")
        self.assertEqual(docs["_archive/2026-12-01-promo.md"]["children"], ["detail.md", "list.md"])

    def test_archive_child_conflict_leaves_main_in_place(self):
        self.write_topic()
        self.write("_archive/2026-12-01-promo/list.md", "# Older list\n")
        self.assertEqual(self.cli("archive", "2026-12-01-promo.md", "--reason", "r", "--yes")[0], 2)
        self.assertTrue((self.root / "2026-12-01-promo.md").is_file())
        self.assertTrue((self.root / "2026-12-01-promo/list.md").is_file())

    def test_candidates(self):
        self.write("2026-11-01-save-doc.sh",
                   "#!/bin/sh\ntee '/x/docs/sessions/2026-11-18-DEMO-23456-export-preview-flows.md' <<'EOF'\nEOF\n")
        self.write("2026-09-01-impl-plan-v2.md", "# 同主題的舊版\n\n- 日期：2026-09-01\n")
        # Parallel analyses of two projects are not duplicates of each other.
        self.write("_project_b-impl-plan-v2.md", "# b 專案\n\n- 日期：2026-09-05\n")
        _, out, _ = self.cli("archive-candidates", "--json")
        found = {c["path"]: c for c in json.loads(out)}
        self.assertEqual(found["2026-11-01-save-doc.sh"]["confidence"], "high")
        self.assertIn("2026-04-23-impl-plan.md", found)  # named as superseded by the v2 document
        self.assertEqual(found["2026-04-23-impl-plan.md"]["superseded_by"], "2026-10-02-impl-plan-v2.md")
        # Same normalized slug: the older one (2026-09-01) is flagged against the newest (2026-10-02).
        self.assertEqual(found["2026-09-01-impl-plan-v2.md"]["confidence"], "low")
        self.assertEqual(found["2026-09-01-impl-plan-v2.md"]["superseded_by"], "2026-10-02-impl-plan-v2.md")
        self.assertNotIn("_project_b-impl-plan-v2.md", found)
        # Candidates must never move anything.
        self.assertTrue((self.root / "2026-04-23-impl-plan.md").exists())

    def test_find_partial_index_match_does_not_hide_full_body_match(self):
        self.write("2026-12-03-partial.md", "# alpha only\n\n- 日期：2026-12-03\n\nNothing else.\n")
        self.write("2026-12-02-full-body.md",
                   "# Unrelated title\n\n- 日期：2026-12-02\n\nIntro line.\n\n## Details\n\nContains alpha and beta together.\n")
        code, out, _ = self.cli("find", "alpha", "beta", "--json")
        self.assertEqual(code, 0)
        names = [r["name"] for r in json.loads(out)["results"]]
        self.assertEqual(names[0], "2026-12-02-full-body.md")
        self.assertIn("2026-12-03-partial.md", names)

    def test_archive_refuses_system_and_index_files(self):
        self.cli("build")
        self.write(sd.ALIASES_NAME, "{}\n")
        self.write(".gitignore", "index.json\n")
        for name in (sd.INDEX_NAME, sd.ALIASES_NAME, ".gitignore"):
            code, _, err = self.cli("archive", name, "--reason", "r", "--yes")
            self.assertEqual(code, 2, msg=name)
            self.assertIn("不可封存", err)
            self.assertTrue((self.root / name).is_file())

    def test_build_warns_only_for_incrementally_updated_bloated_main_docs(self):
        big = "# Big\n\n- 日期：2026-12-19\n\n" + ("x" * sd.BLOAT_THRESHOLD_BYTES) + "\n"
        self.write("2026-12-01-old-big.md", big)
        # Initial build (no cached index) must not spam hints for pre-existing large docs.
        code, _, err = self.cli("build")
        self.assertEqual(code, 0)
        self.assertNotIn("[hint]", err)
        # Force rebuild must also stay quiet.
        code, _, err = self.cli("build", "--force")
        self.assertEqual(code, 0)
        self.assertNotIn("[hint]", err)
        # Incrementally adding a large main doc warns once, without re-warning old-big.
        self.write("2026-12-19-new-big.md", big)
        self.write("2026-12-19-new-big/child.md", big)
        self.write("_archive/2026-12-19-arch-big.md", big)
        code, _, err = self.cli("build")
        self.assertEqual(code, 0)
        self.assertIn("2026-12-19-new-big.md", err)
        self.assertNotIn("2026-12-01-old-big.md", err)
        self.assertNotIn("child.md", err)
        self.assertNotIn("arch-big.md", err)
        # Next build with no edits does not repeat the hint.
        code, _, err = self.cli("build")
        self.assertEqual(code, 0)
        self.assertNotIn("[hint]", err)

    def test_keywords_metadata_parsed_and_ranked_between_filename_and_title(self):
        self.write(
            "2026-12-10-title-only.md",
            "# cleanup 紀錄\n\n- 日期：2026-12-10\n\n## 內容\n\n一般標題。\n",
        )
        self.write(
            "2026-12-09-disk-maintenance.md",
            "# 磁碟維護紀錄\n\n- 日期：2026-12-09\n- 關鍵字：暫存檔清理、temp cleanup, disk space；temp cleanup\n\n## 內容\n\n細節。\n",
        )
        code, out, _ = self.cli("find", "cleanup", "--json")
        self.assertEqual(code, 0)
        results = json.loads(out)["results"]
        self.assertEqual(results[0]["name"], "2026-12-09-disk-maintenance.md")
        self.assertEqual(results[0]["match"], ["keyword"])
        self.assertEqual(results[0]["keywords"], ["disk space", "temp cleanup", "暫存檔清理"])
        self.assertEqual(results[1]["name"], "2026-12-10-title-only.md")
        self.assertEqual(results[1]["match"], ["title"])

        # Schema v3 cache automatically upgrades to v4 and populates keywords.
        index_path = self.root / sd.INDEX_NAME
        legacy = json.loads(index_path.read_text(encoding="utf-8"))
        legacy["version"] = 3
        for d in legacy["docs"]:
            d.pop("keywords", None)
        index_path.write_text(json.dumps(legacy), encoding="utf-8")
        code, out, _ = self.cli("find", "暫存檔清理", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["results"][0]["name"], "2026-12-09-disk-maintenance.md")
        self.assertEqual(sd.load_index(self.root)["version"], sd.SCHEMA_VERSION)

    def test_include_spec_search_outline_read_and_archive_protection(self):
        # Place sessions/ and spec/ as siblings inside a temporary docs/ parent.
        parent = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(parent, ignore_errors=True))
        sessions = parent / "sessions"
        spec = parent / "spec"
        (sessions / "2026-12-01-note.md").parent.mkdir(parents=True)
        (sessions / "2026-12-01-note.md").write_text("# Session Note\n\n- 日期：2026-12-01\n", encoding="utf-8")
        (spec / "storage-migration").mkdir(parents=True)
        (spec / "redis-sentinel-architecture.md").write_text(
            "# Redis Sentinel Architecture\n\n## Topology\n\nMaster and replica.\n", encoding="utf-8",
        )
        (spec / "storage-migration" / "database.md").write_text(
            "# Storage Migration Database\n\n- 關鍵字：file-migration\n\n## Schema\n\nColumns.\n", encoding="utf-8",
        )

        # Default find excludes spec.
        code, _, _ = run_cli("--dir", str(sessions), "find", "Sentinel")
        self.assertEqual(code, 1)

        # Nested specs are indexed without a corresponding main document.
        code, out, _ = run_cli("--dir", str(sessions), "find", "Sentinel", "--include-spec")
        self.assertEqual(code, 0, out)
        self.assertIn("[spec]", out)
        self.assertIn("spec/redis-sentinel-architecture.md", out)
        code, out, _ = run_cli("--dir", str(sessions), "find", "file-migration", "--include-spec", "--json")
        self.assertEqual(code, 0, out)
        res = json.loads(out)["results"][0]
        self.assertEqual(res["source"], "spec")
        self.assertTrue(res["path"].endswith("storage-migration/database.md"))

        # outline and read work via absolute path, spec/ prefix, and --include-spec query.
        code, out, _ = run_cli("--dir", str(sessions), "outline", res["path"])
        self.assertEqual(code, 0)
        self.assertIn("## Schema", out)
        code, out, _ = run_cli("--dir", str(sessions), "read", "spec/storage-migration/database.md", "--section", "Schema")
        self.assertEqual(code, 0)
        self.assertIn("Columns.", out)
        self.assertIn("<!-- spec/storage-migration/database.md", out)
        code, out, _ = run_cli("--dir", str(sessions), "read", "Sentinel", "--include-spec")
        self.assertEqual(code, 0)
        self.assertIn("Master and replica.", out)

        # archive and archive-candidates must never touch spec files.
        code, out, _ = run_cli("--dir", str(sessions), "archive-candidates", "--json")
        self.assertEqual(code, 0)
        self.assertFalse(any("redis" in c["path"] or "database" in c["path"] for c in json.loads(out)))
        for bad_ref in ("spec/redis-sentinel-architecture.md", str(spec / "redis-sentinel-architecture.md")):
            code, _, err = run_cli("--dir", str(sessions), "archive", bad_ref, "--reason", "r", "--yes")
            self.assertEqual(code, 2)
            self.assertIn("不可封存", err)

    def test_personal_layout_through_legacy_workspace_symlink(self):
        sessions = self.root / "agent-sessions" / "sessions"
        spec = sessions.parent / "spec"
        sessions.mkdir(parents=True)
        spec.mkdir()
        (spec / "design.md").write_text("# Shared topology\n", encoding="utf-8")
        legacy = self.root / "copilot" / "docs"
        legacy.parent.mkdir()
        legacy.symlink_to(sessions.parent, target_is_directory=True)
        code, out, _ = run_cli("--dir", str(legacy / "sessions"), "find", "topology", "--include-spec")
        self.assertEqual(code, 0)
        self.assertIn("spec/design.md", out)

    def test_archive_personal_paths_and_respect_spec_override(self):
        sessions = self.root / "agent-sessions" / "sessions"
        spec = self.root / "custom-specs"
        (sessions / "spec").mkdir(parents=True)
        spec.mkdir()
        (spec / "design.md").write_text("# Shared topology\n", encoding="utf-8")
        (sessions / "spec.md").write_text("# Session notes\n", encoding="utf-8")
        child = sessions / "spec" / "design.md"
        child.write_text("# Session draft\n", encoding="utf-8")
        referrer = sessions / "reference.md"
        referrer.write_text(f"# Reference\n\n[{child.name}]({child})\n", encoding="utf-8")
        save_script = sessions / "save-note.sh"
        save_script.write_text(f"tee '{sessions / 'spec.md'}'\n", encoding="utf-8")
        flags = ("--dir", str(sessions), "--spec-dir", str(spec))

        code, out, _ = run_cli(*flags, "archive-candidates", "--json")
        self.assertEqual(code, 0)
        self.assertIn("save-note.sh", {item["path"] for item in json.loads(out)})
        self.assertEqual(sd.load_index(sessions)["spec_dir"], str(spec.resolve()))
        code, _, err = run_cli(*flags, "archive", "spec/design.md", "--reason", "r", "--yes")
        self.assertEqual(code, 2)
        self.assertIn("不可封存", err)
        code, _, err = run_cli(*flags, "archive", str(child), "--reason", "r", "--yes", "--update-links")
        self.assertEqual(code, 0, err)
        archived = sessions / "_archive" / "spec" / "design.md"
        self.assertTrue(archived.is_file())
        self.assertIn(str(archived), referrer.read_text(encoding="utf-8"))
        self.assertTrue((spec / "design.md").is_file())
        self.assertEqual(sd.load_index(sessions)["spec_dir"], str(spec.resolve()))

    # ---- spec-hint (Rule of Two)
    def test_rule_of_two_read_history_anti_false_positive_and_dismiss_flow(self):
        today = sd.date.today()
        recent_date = today.isoformat()
        old_date = (today.replace(year=today.year - 1) if today.month == 1 and today.day < 20 else sd.date.fromordinal(today.toordinal() - 20)).isoformat()
        self.write(f"{recent_date}-fresh-wip.md", f"# 新建草稿\n\n- 日期：{recent_date}\n- 狀態：進行中\n\n內容。\n")
        self.write(f"{recent_date}-review-pending.md", f"# 盤點完成待決定\n\n- 日期：{recent_date}\n- 狀態：已完成盤點，待決定項目\n\n內容。\n")
        self.write(f"{old_date}-mature-topic.md", f"# 成熟設計\n\n- 日期：{old_date}\n\n## 內容\n\n正文。\n")

        ctx_a = {"cwd": "/work/repo", "branch": "feature/DEMO-100", "jira": "DEMO-100"}
        ctx_b = {"cwd": "/work/repo", "branch": "feature/DEMO-200", "jira": "DEMO-200"}

        # Fresh WIP doc (and "已完成...待決定") must NOT trigger even when switching context.
        with patch.object(sd, "current_read_context", return_value=ctx_a):
            self.assertEqual(self.cli("read", f"{recent_date}-fresh-wip.md")[0], 0)
            self.assertEqual(self.cli("read", f"{recent_date}-review-pending.md")[0], 0)
        with patch.object(sd, "current_read_context", return_value=ctx_b):
            _, _, err1 = self.cli("read", f"{recent_date}-fresh-wip.md")
            _, _, err2 = self.cli("read", f"{recent_date}-review-pending.md")
            self.assertNotIn("[hint]", err1)
            self.assertNotIn("[hint]", err2)

        # Same branch repeated read on mature doc must NOT trigger (anti-false-positive).
        with patch.object(sd, "current_read_context", return_value=ctx_a):
            self.assertNotIn("[hint]", self.cli("read", f"{old_date}-mature-topic.md")[2])
            self.assertNotIn("[hint]", self.cli("read", f"{old_date}-mature-topic.md")[2])

        # Switching task/Jira on mature doc triggers [hint] on stderr while stdout stays clean.
        with patch.object(sd, "current_read_context", return_value=ctx_b):
            code, out, err = self.cli("read", f"{old_date}-mature-topic.md")
            self.assertEqual(code, 0)
            self.assertIn("正文。", out)
            self.assertNotIn("[hint]", out)
            self.assertIn("[hint]", err)
            self.assertIn("DEMO-100 → DEMO-200", err)

        # Dismiss suppresses future hints; reset re-enables them.
        self.assertEqual(self.cli("spec-hint", "dismiss", f"{old_date}-mature-topic.md")[0], 0)
        with patch.object(sd, "current_read_context", return_value=ctx_a):
            self.assertNotIn("[hint]", self.cli("read", f"{old_date}-mature-topic.md")[2])
        self.assertEqual(self.cli("spec-hint", "reset", f"{old_date}-mature-topic.md")[0], 0)
        with patch.object(sd, "current_read_context", return_value=ctx_a):
            self.assertIn("[hint]", self.cli("read", f"{old_date}-mature-topic.md")[2])

        # Promoted suppresses hints and appears in list --json.
        self.assertEqual(
            self.cli("spec-hint", "promoted", f"{old_date}-mature-topic.md", "--spec", "docs/spec/mature.md")[0], 0,
        )
        code, out, _ = self.cli("spec-hint", "list", "--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["entries"][f"{old_date}-mature-topic.md"]["status"], "promoted")
        self.assertEqual(data["entries"][f"{old_date}-mature-topic.md"]["spec"], "docs/spec/mature.md")

    def test_rule_of_two_cross_doc_references_and_readonly_state_graceful(self):
        old_date = sd.date.fromordinal(sd.date.today().toordinal() - 30).isoformat()
        target = f"{old_date}-shared-design.md"
        self.write(target, f"# 共用設計\n\n- 日期：{old_date}\n- Jira：DEMO-100\n\n正文。\n")
        self.write("2026-12-01-task1.md", f"# 任務 1\n\n- Jira：DEMO-201\n\n參考 {target}。\n")
        self.write("2026-12-02-task2.md", f"# 任務 2\n\n- Jira：DEMO-202\n\n參考 {target}。\n")

        # Empty local read history: cross-doc references from 2 distinct Jira tasks still trigger [hint].
        code, out, err = self.cli("read", target, "--no-track")
        self.assertEqual(code, 0)
        self.assertIn("正文。", out)
        self.assertIn("[hint]", err)
        self.assertIn("2 份不同任務文件引用", err)
        self.assertFalse((self.state / sd.READ_HISTORY_NAME).exists())

        # spec-hint list surfaces the cross-ref candidate.
        code, out, _ = self.cli("spec-hint", "list", "--json")
        self.assertEqual(code, 0)
        paths = [c["path"] for c in json.loads(out)["cross_ref_candidates"]]
        self.assertIn(target, paths)

        # Read-only / unwritable state path must never break `read`.
        bad_state = self.root / "not-a-dir"
        bad_state.write_text("file", encoding="utf-8")
        with patch.dict(os.environ, {sd.ENV_STATE_DIR: str(bad_state)}):
            code, out, _ = self.cli("read", target)
            self.assertEqual(code, 0)
            self.assertIn("正文。", out)


class CommitTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name).resolve()
        self.root = self.repo / "docs" / "sessions"
        self.root.mkdir(parents=True)
        (self.repo / "docs" / "spec").mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "SESSION_DOCS_"))}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        env_patch = patch.dict(os.environ, env, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "tester")
        self.git("config", "user.email", "tester@example.com")
        self.write("base.md", "# 基礎\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "init")

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def git(self, *argv):
        return subprocess.run(["git", "-C", str(self.repo), *argv], check=True,
                              capture_output=True, text=True).stdout.strip()

    def cli(self, *argv):
        return run_cli("--dir", str(self.root), *argv)

    def head_files(self):
        return self.git("-c", "core.quotePath=false", "show", "--name-only", "--format=", "HEAD").splitlines()

    def test_commits_only_named_file_and_keeps_other_staged_work(self):
        self.write("2026-12-01-DEMO-12345-topic.md", "# 主題\n")
        self.write("other.md", "# 其他 session 寫到一半\n")
        self.write("base.md", "# 基礎\n\n別人已 stage 的修改\n")
        self.git("add", "docs/sessions/base.md")
        code, out, err = self.cli("commit", "2026-12-01-DEMO-12345-topic.md", "-m", "新增主題分析",
                                  "--trailer", "Co-Authored-By: Bot <bot@example.com>")
        self.assertEqual(code, 0, err)
        self.assertIn("未 push", out)
        self.assertEqual(self.head_files(), ["docs/sessions/2026-12-01-DEMO-12345-topic.md"])
        self.assertEqual(self.git("log", "-1", "--format=%B"),
                         "docs: 新增主題分析 [DEMO-12345]\n\nCo-Authored-By: Bot <bot@example.com>")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "docs/sessions/base.md")
        self.assertIn("?? docs/sessions/other.md", self.git("status", "--porcelain"))

    def test_relative_paths_do_not_depend_on_working_directory(self):
        self.write("topic.md", "# 主文件")
        child = self.write("topic/topic.md", "# 子文件")
        with patch.object(Path, "cwd", return_value=child.parent):
            self.assertEqual(self.cli("commit", "topic.md", "-m", "新增主文件")[0], 0)
        self.assertEqual(self.head_files(), ["docs/sessions/topic.md"])

    def test_stats_excludes_report_and_non_markdown_commits(self):
        self.assertEqual(self.cli("stats", "--save")[0], 0)
        self.write("data.json", "{}")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "Update session-growth.md")
        data = json.loads(self.cli("stats", "--json")[1])
        self.assertEqual(sum(row["commits"] for row in data["months"]), 1)
        self.assertEqual(sum(row["documents"] for row in data["months"]), 1)

    def test_stats_protects_symlinks_and_quoted_marker(self):
        report = self.write(sd.GROWTH_NAME, "# 手寫內容\n" + sd.GROWTH_MARKER)
        self.assertEqual(self.cli("stats", "--save")[0], 2)
        report.unlink()
        report.symlink_to(self.root / "base.md")
        self.assertEqual(self.cli("stats", "--save")[0], 2)
        self.assertTrue(report.is_symlink())

    def test_literal_and_non_ascii_names(self):
        self.write("筆記[ab].md", "# 筆記\n")
        self.write("筆記a.md", "# 不可被 glob 帶入\n")
        self.assertEqual(self.cli("commit", "筆記[ab].md", "-m", "新增筆記")[0], 0)
        self.assertEqual(self.head_files(), ["docs/sessions/筆記[ab].md"])

    def test_jira_detection_and_overrides(self):
        release = self.write("2026-12-29-SERVICE-0105-aes-256.md", "# 上版\n")
        self.assertEqual(sd.commit_keys(release, self.root), ["SERVICE-0105"])
        header = self.write("topic.md", "# PR-1234 與 DEMO-999\n\n- Jira：DEMO-111、DEMO-222\n\n## 內容\n\nDEMO-333\n")
        self.assertEqual(sd.commit_keys(header, self.root), ["DEMO-111", "DEMO-222"])
        child = self.write("2026-12-01-DEMO-444-x/child.md", "# 子文件\n")
        self.assertEqual(sd.commit_keys(child, self.root), ["DEMO-444"])
        self.assertIn("摘要 [DEMO-7]", self.cli("commit", "topic.md", "-m", "摘要", "--jira", "demo-7", "--dry-run")[1])
        self.assertNotIn("[DEMO", self.cli("commit", "topic.md", "-m", "摘要", "--no-jira", "--dry-run")[1])
        self.write("many.md", "# 盤點\n\n- Jira：DEMO-111、DEMO-222、DEMO-333、DEMO-444\n")
        code, out, err = self.cli("commit", "many.md", "-m", "盤點", "--dry-run")
        self.assertNotIn("[DEMO", out)
        self.assertIn("--jira", err)

    def test_dry_run_and_unchanged_do_not_commit(self):
        head = self.git("rev-parse", "HEAD")
        self.write("new.md", "# 新\n")
        self.assertEqual(self.cli("commit", "new.md", "-m", "新增", "--dry-run")[0], 0)
        code, out, _ = self.cli("commit", "base.md", "-m", "更新")
        self.assertEqual(code, 0)
        self.assertIn("沒有變更", out)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "")

    def test_rejects_paths_and_messages_out_of_scope(self):
        (self.repo / "README.md").write_text("# x\n", encoding="utf-8")
        self.write("data.json", "{}")
        self.write("new.md", "# 新\n")
        (self.root / "link.md").symlink_to(self.repo / "README.md")
        for bad in ("../../README.md", str(self.repo / "README.md"), "data.json", "link.md", "missing.md", "."):
            self.assertEqual(self.cli("commit", bad, "-m", "摘要")[0], 2, bad)
        for bad in ("", "第一行\n第二行", "docs: 重複前綴", "摘要 [DEMO-1]"):
            self.assertEqual(self.cli("commit", "new.md", "-m", bad)[0], 2, bad)
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")

    def test_failed_commit_unstages_new_file(self):
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho blocked >&2\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        self.write("new.md", "# 新\n")
        code, _, err = self.cli("commit", "new.md", "-m", "新增")
        self.assertEqual(code, 2)
        self.assertIn("blocked", err)
        self.assertEqual(self.git("status", "--porcelain"), "?? docs/sessions/new.md")

    def test_detached_head_is_refused(self):
        self.git("checkout", "-q", "--detach")
        self.write("new.md", "# 新\n")
        self.assertEqual(self.cli("commit", "new.md", "-m", "新增")[0], 2)

    def test_pending_lists_documents_and_uncovered_changes(self):
        self.write("2026-12-01-DEMO-12345-topic.md", "# 主題\n")
        self.write("data.json", "{}")
        (self.repo / "docs" / "spec" / "規格.md").write_text("# 規格\n", encoding="utf-8")
        (self.root / "base.md").unlink()
        code, out, _ = self.cli("pending", "--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual({Path(d["path"]).name: d["jira"] for d in data["documents"]},
                         {"2026-12-01-DEMO-12345-topic.md": ["DEMO-12345"], "規格.md": []})
        self.assertEqual({Path(d["path"]).name for d in data["not_covered"]}, {"data.json", "base.md"})
        self.assertEqual(self.cli("commit", "spec/規格.md", "-m", "新增規格")[0], 0)

    def test_stats_counts_by_document_month_and_saves_record(self):
        self.write("2026-10-05-a.md", "# A\n\n1\n2\n")
        self.write("2026-10-06-b.md", "# B\n")
        self.write("2026-10-05-a/child.md", "# 子\n\n- 日期：2026-10-07\n")
        self.write("_archive/2026-08-01-old.md", "# 舊\n")
        (self.root / "base.md").unlink()
        self.git("add", "-A")
        for day, subject in (("2026-10-05", "Update 2026-10-05-a.md"), ("2026-10-05", "docs: 補充結論")):
            with patch.dict(os.environ, {"GIT_AUTHOR_DATE": f"{day}T12:00:00"}):
                self.git("commit", "-q", "--allow-empty", "-m", subject)
                self.write("2026-10-06-b.md", f"# B\n{subject}\n")
                self.git("add", "-A")
        code, out, _ = self.cli("stats", "--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        months = {m["month"]: m for m in data["months"]}
        self.assertEqual(months["2026-09"], {"month": "2026-09", "documents": 0, "median_lines": None,
                                             "commits": 0, "default_subjects": 0})  # empty months are kept
        self.assertEqual(months["2026-08"]["documents"], 1)
        self.assertEqual(months["2026-10"], {"month": "2026-10", "documents": 2, "median_lines": 3,
                                             "commits": 2, "default_subjects": 1})  # the child is not counted
        self.assertEqual(data["bloated"], 0)

        self.assertEqual(self.cli("stats", "--save")[0], 0)
        saved = (self.root / sd.GROWTH_NAME).read_text(encoding="utf-8")
        self.assertIn("| 2026-10 | 50%（1/2） | 2 | 3 |", saved)
        self.assertEqual(json.loads(self.cli("stats", "--json")[1])["months"], data["months"])
        self.assertEqual(self.cli("stats", "--save")[0], 0)
        self.write(sd.GROWTH_NAME, "# 手寫內容\n")
        self.assertEqual(self.cli("stats", "--save")[0], 2)
        self.assertEqual((self.root / sd.GROWTH_NAME).read_text(encoding="utf-8"), "# 手寫內容\n")


if __name__ == "__main__":
    unittest.main()
