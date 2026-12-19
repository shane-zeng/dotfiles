#!/usr/bin/env python3
"""Index, search and read the user's saved session documents.

Session documents are Markdown files saved in the configured directory. This tool keeps a
derived index (index.json) next to them so a request such as "read session
DEMO-12345" can be answered without the user pasting a path.

Stdlib only, Python 3.9+. Everything except `archive --yes` is read-only with
respect to the documents; `find`, `outline`, `read` and `archive-candidates`
only refresh the derived index.

Commands:
  build                      rebuild or refresh the index (warns on newly bloated >= 30 KB main docs)
  find QUERY...              locate documents (Jira, PR, date, title, keyword, alias, body; --include-spec)
  outline REF                list the headings of a document with line ranges
  read REF [--section S]     print a whole document or only one section (tracks Rule-of-Two hints)
  spec-hint ACTION [REF]     list, dismiss, mark promoted, or reset Rule-of-Two spec reminders
  archive-candidates         propose documents that look archivable (never moves anything)
  archive REF --reason R     move a document into _archive/ (dry-run unless --yes)

REF is an absolute path, a path relative to the sessions directory, a file name,
or a query that resolves to exactly one document.

Exit codes: 0 ok, 1 nothing found, 2 usage or environment error, 3 ambiguous.
"""
from __future__ import annotations

import argparse
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ENV_DIR = "SESSION_DOCS_DIR"
ENV_SPEC_DIR = "SESSION_DOCS_SPEC_DIR"
ENV_STATE_DIR = "SESSION_DOCS_STATE_DIR"
ENV_REPO_PREFIXES = "SESSION_DOCS_REPO_PREFIXES"
INDEX_NAME = "index.json"
ALIASES_NAME = "index.aliases.json"
CONFIG_NAME = "index.config.json"
ARCHIVE_DIR = "_archive"
SPEC_PREFIX = "spec/"
MANIFEST_NAME = "manifest.json"
READ_HISTORY_NAME = "read-history.jsonl"
SPEC_HINTS_NAME = "spec-hints.json"
SCHEMA_VERSION = 4
HEADER_LINES = 40
BODY_PREVIEW = 110
BLOAT_THRESHOLD_BYTES = 30 * 1024
MATURE_DOC_DAYS = 14
CONTEXT_GAP_DAYS = 7
DEFAULT_BRANCHES = {"main", "master", "develop", "dev", "HEAD"}
_UNSET = object()

# Upper-case prefixes that look like Jira keys but are not (SHA-256, ISO-8601, ...).
JIRA_BLOCKLIST = {
    "SHA", "UTF", "ISO", "RFC", "AES", "RSA", "MD", "HTTP", "TLS", "SSL", "CVE", "PHP",
    "PSR", "ANSI", "CWE", "OWASP", "HS", "RS", "ES", "UTC", "GMT", "ECMA", "IEEE",
}
QUERY_STOPWORDS = {
    "session", "sessions", "doc", "docs", "document", "documents", "文件", "文檔", "那份",
    "這份", "一份", "的", "讀", "看", "看一下", "讀取", "read", "the", "那個", "這個", "紀錄",
}

RE_FENCE_OPEN = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
RE_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
RE_META = re.compile(r"^\s*(?:[-*]|>)\s*\**([^:：*\n]{1,12}?)\**\s*[:：]\s*(.+?)\s*$")
RE_FILE_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})-")
RE_ANY_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
RE_JIRA = re.compile(r"\b([A-Za-z]{2,6})-(\d{3,6})\b")
RE_PR_FILE = re.compile(r"(?<![a-z])pr[-_]?(\d{3,5})(?!\d)", re.I)
RE_PR_URL = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
RE_PR_REPO_REF = re.compile(r"\b([\w.-]+/[\w.-]+)#(\d{3,5})\b")
RE_PR_LABEL = re.compile(r"\bPR\s*#?\s*(\d{3,5})\b", re.I)
RE_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
RE_MD_REF = re.compile(r"([A-Za-z0-9_\-.一-鿿]+\.md)\b")
RE_QUERY_PR = re.compile(r"(?:\bpr[\s_-]*#?|#)\s*(\d{3,5})\b", re.I)
RE_QUERY_JIRA = re.compile(r"\b([A-Za-z]{2,6})[\s_-]*(\d{3,6})\b")
RE_QUERY_DATE = re.compile(r"\b(20\d{2}-\d{2}(?:-\d{2})?)\b")
RE_FINISHED_STATUS = re.compile(r"已完成|已上線|已合併|已結案|已結束|\bdone\b|\bmerged\b|\bclosed\b", re.I)
RE_ACTIVE_STATUS = re.compile(r"進行中|待決定|待處理|待確認|待實作|草稿|in progress|\bwip\b|\bopen\b|\btodo\b", re.I)


# --------------------------------------------------------------------------- paths

def docs_root(arg_dir: Optional[str]) -> Path:
    configured_dir = arg_dir or os.environ.get(ENV_DIR)
    if not configured_dir:
        die(f"session directory is not configured (use --dir or set {ENV_DIR})", 2)
    root = Path(configured_dir).expanduser()
    if not root.is_dir():
        die(f"sessions directory not found: {root} (use --dir or set {ENV_DIR})", 2)
    return root


def spec_root_for(root: Path, arg_spec_dir: Optional[str] = None) -> Optional[Path]:
    """Locate specs: --spec-dir > $SESSION_DOCS_SPEC_DIR > sibling spec/."""
    if arg_spec_dir is not None:
        spec = Path(arg_spec_dir).expanduser()
        if not spec.is_dir():
            die(f"spec directory not found: {spec}", 2)
        return spec
    if ENV_SPEC_DIR in os.environ:
        env_val = os.environ[ENV_SPEC_DIR].strip()
        if not env_val:
            return None
        spec = Path(env_val).expanduser()
        return spec if spec.is_dir() else None
    sibling = root.resolve().parent / "spec"
    return sibling if sibling.is_dir() and not sibling.is_symlink() else None


def doc_file(root: Path, spec_root: Optional[Path], doc: Dict[str, Any]) -> Path:
    if doc.get("source") == "spec":
        if spec_root is None:
            die(f"spec directory is unavailable for {doc['path']}", 2)
        return spec_root / doc["path"]
    return root / doc["path"]


def is_path_within(path: Path, parent: Path) -> Optional[str]:
    try:
        return path.resolve().relative_to(parent.resolve()).as_posix()
    except ValueError:
        return None


def die(message: str, code: int = 2) -> None:
    print(f"error: {message}", file=sys.stderr)
    sys.exit(code)


def list_docs(root: Path) -> List[str]:
    """Index one level of topic folders. A separately archived child can have a live parent."""
    found = []
    for base in (root, root / ARCHIVE_DIR):
        if not base.is_dir() or (base != root and base.is_symlink()):
            continue
        for path in base.iterdir():
            if path.name.startswith(".") or path.is_symlink():
                continue
            if path.is_file() and path.suffix == ".md":
                found.append(str(path.relative_to(root)))
            elif path.is_dir() and not path.name.startswith("_"):
                main = f"{path.name}.md"
                if (base / main).is_file() or (root / main).is_file():
                    found.extend(str(p.relative_to(root)) for p in path.glob("*.md")
                                 if not p.name.startswith(".") and p.is_file() and not p.is_symlink())
    return sorted(found)


def list_spec_docs(spec_root: Path) -> List[str]:
    """Recursively list Markdown specs, skipping dotfiles and symlinks."""
    found: List[str] = []

    def walk(directory: Path) -> None:
        for path in directory.iterdir():
            if path.name.startswith(".") or path.is_symlink():
                continue
            if path.is_dir():
                walk(path)
            elif path.is_file() and path.suffix == ".md":
                found.append(path.relative_to(spec_root).as_posix())

    walk(spec_root)
    return sorted(found)


# --------------------------------------------------------------------------- parsing

def clean_inline(text: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[*_`]+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_headings(lines: List[str]) -> List[Dict[str, Any]]:
    """Headings with 1-based line numbers; lines inside code fences are ignored."""
    headings: List[Dict[str, Any]] = []
    fence: Optional[Tuple[str, int]] = None
    for number, line in enumerate(lines, 1):
        opener = RE_FENCE_OPEN.match(line)
        if fence is None:
            if opener:
                marker = opener.group(1)
                fence = (marker[0], len(marker))
                continue
        else:
            stripped = line.strip()
            if stripped and set(stripped) == {fence[0]} and len(stripped) >= fence[1]:
                fence = None
            continue
        match = RE_HEADING.match(line)
        if match:
            headings.append({"level": len(match.group(1)), "title": clean_inline(match.group(2)), "line": number})
    return headings


def valid_date(year: str, month: str, day: str) -> Optional[str]:
    try:
        return date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return None


def jira_keys(text: str) -> List[str]:
    keys = set()
    for prefix, number in RE_JIRA.findall(text):
        if prefix.upper() not in JIRA_BLOCKLIST:
            keys.add(f"{prefix.upper()}-{number}")
    return sorted(keys)


def parse_text(rel: str, text: str, repo_pattern: Optional[re.Pattern[str]] = None) -> Dict[str, Any]:
    name = rel.split("/")[-1]
    lines = text.splitlines()
    headings = parse_headings(lines)
    title = next((h["title"] for h in headings if h["level"] == 1), name[:-3])

    # Header zone: the metadata bullets between the title and the first section.
    zone_end = min(HEADER_LINES, len(lines))
    for h in headings:
        if h["level"] >= 2 and h["line"] <= zone_end:
            zone_end = h["line"] - 1
            break
    zone_lines = lines[:zone_end]
    zone = "\n".join(zone_lines)
    scan = f"{name}\n{title}\n{zone}"

    meta: Dict[str, str] = {}
    for line in zone_lines:
        m = RE_META.match(line)
        if m and m.group(1).strip() not in meta:
            meta[m.group(1).strip()] = clean_inline(m.group(2))

    doc_date, date_source = None, None
    fm = RE_FILE_DATE.match(name)
    if fm:
        doc_date = valid_date(*fm.groups())
        date_source = "filename" if doc_date else None
    if not doc_date:
        for key in ("日期", "整理日期", "date", "Date"):
            if key in meta:
                dm = RE_ANY_DATE.search(meta[key])
                if dm and valid_date(*dm.groups()):
                    doc_date, date_source = valid_date(*dm.groups()), "header"
                    break

    prs: Dict[int, Optional[str]] = {}
    repos = set()
    for m in RE_PR_FILE.finditer(name):
        prs.setdefault(int(m.group(1)), None)
    for pattern in (RE_PR_URL, RE_PR_REPO_REF):
        for m in pattern.finditer(zone):
            owner_repo, number = m.groups()
            prs[int(number)] = owner_repo
            repos.add(owner_repo.split("/", 1)[1].lower())
    for m in RE_PR_LABEL.finditer(f"{title}\n{zone}"):
        prs.setdefault(int(m.group(1)), None)

    if repo_pattern is not None:
        repos.update(repo_pattern.findall(scan.lower()))

    summary = ""
    for key in ("結論", "摘要", "目的", "範圍"):
        if key in meta:
            summary = meta[key]
            break
    if not summary:
        in_fence = False
        for line in lines[1:80]:
            if RE_FENCE_OPEN.match(line):
                in_fence = not in_fence
                continue
            stripped = line.strip()
            if (in_fence or not stripped or stripped.startswith(("#", "|", ">", "-", "*", "```"))
                    or RE_META.match(line)):
                continue
            summary = clean_inline(stripped)
            break
    status = meta.get("狀態") or meta.get("status") or meta.get("Status") or ""
    # 說明: when the document is worth reading; 主文件: the parent of a split-off document.
    note = meta.get("說明") or meta.get("note") or meta.get("Note") or ""
    parent = meta.get("主文件") or ""
    raw_keywords = meta.get("關鍵字") or meta.get("keywords") or meta.get("Keywords") or ""
    keywords = sorted({
        part for part in (clean_inline(item) for item in re.split(r"[,，、;；]+", raw_keywords))
        if part
    })

    return {
        "path": rel,
        "name": name,
        "archived": rel.startswith(ARCHIVE_DIR + "/"),
        "date": doc_date,
        "date_source": date_source,
        "title": title,
        "summary": summary[:160],
        "status": status[:160],
        "note": clean_inline(note)[:200],
        "parent": clean_inline(parent)[:160],
        "keywords": keywords,
        "jira": jira_keys(scan),
        "jira_mentions": jira_keys(text)[:30],
        "prs": [{"number": n, "repo": r} for n, r in sorted(prs.items())],
        "repos": sorted(repos),
        "chat_ids": sorted({u.lower() for u in RE_UUID.findall(zone)}),
        "headings": headings,
        "md_refs": sorted({r for r in RE_MD_REF.findall(text) if r != name}),
    }


# --------------------------------------------------------------------------- sidecars

def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json_if_changed(path: Path, data: Any) -> bool:
    text = json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return True


def load_manifest(root: Path) -> Dict[str, Any]:
    data = read_json(root / ARCHIVE_DIR / MANIFEST_NAME, {})
    return data.get("entries", {}) if isinstance(data, dict) else {}


def save_manifest(root: Path, entries: Dict[str, Any]) -> None:
    write_json_if_changed(root / ARCHIVE_DIR / MANIFEST_NAME, {"version": 1, "entries": entries})


def aliases_for(doc: Dict[str, Any], table: Dict[str, List[str]]) -> List[str]:
    found: List[str] = []
    for key, values in table.items():
        if key in (doc["path"], doc["name"]) or fnmatch.fnmatch(doc["name"], key) or fnmatch.fnmatch(doc["path"], key):
            found += [v for v in values if isinstance(v, str)]
    return sorted(set(found))


# --------------------------------------------------------------------------- git helpers

def git(root: Path, *args: str) -> Optional[str]:
    try:
        out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def fallback_date(root: Path, rel: str) -> Tuple[Optional[str], str]:
    """Date for undated documents: first commit date (stable across clones), else mtime."""
    first = git(root, "log", "--diff-filter=A", "--follow", "--format=%ad", "--date=short", "--", rel)
    if first:
        return first.splitlines()[-1], "git"
    try:
        return datetime.fromtimestamp((root / rel).stat().st_mtime).date().isoformat(), "mtime"
    except OSError:
        return None, "unknown"


# --------------------------------------------------------------------------- index

def load_index(root: Path) -> Dict[str, Any]:
    data = read_json(root / INDEX_NAME, {})
    return data if isinstance(data, dict) and data.get("version") == SCHEMA_VERSION else {}


def configured_repo_prefixes(root: Path) -> List[str]:
    """Repository name prefixes: the environment variable when it is set (even empty), else index.config.json.

    The config file lives with the documents so every agent indexes them the same way; an agent that saw a
    different prefix list would reparse every document and produce different index results. A malformed file is
    an error rather than "no prefixes" for the same reason.
    """
    if ENV_REPO_PREFIXES in os.environ:
        configured = os.environ[ENV_REPO_PREFIXES].split(",")
    else:
        path = root / CONFIG_NAME
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            die(f"cannot read {path}: {exc}", 2)
        configured = data.get("repo_prefixes", []) if isinstance(data, dict) else None
        if not isinstance(configured, list) or not all(isinstance(p, str) for p in configured):
            die(f"{path}: repo_prefixes must be a list of strings", 2)
    return sorted({prefix.strip().lower() for prefix in configured if prefix.strip()})


def refresh(
    root: Path,
    write: bool = True,
    force: bool = False,
    warn_bloated: bool = False,
    spec_root: Any = _UNSET,
) -> Dict[str, Any]:
    if spec_root is _UNSET:
        spec_root = spec_root_for(root)
    spec_dir_str = str(spec_root.resolve()) if spec_root else ""
    repo_prefixes = configured_repo_prefixes(root)
    repo_pattern = None
    if repo_prefixes:
        alternatives = "|".join(re.escape(prefix) for prefix in repo_prefixes)
        repo_pattern = re.compile(rf"\b(?:{alternatives})-[a-z0-9]+(?:-[a-z0-9]+)*\b")
    cached_index = load_index(root)
    previous = {}
    previous_spec = {}
    if cached_index.get("repo_prefixes") == repo_prefixes:
        previous = {d["path"]: d for d in cached_index.get("docs", [])}
        if cached_index.get("spec_dir") == spec_dir_str:
            previous_spec = {d["path"]: d for d in cached_index.get("spec_docs", [])}
    incremental = bool(previous) and not force
    aliases = read_json(root / ALIASES_NAME, {})
    manifest = load_manifest(root)
    docs: List[Dict[str, Any]] = []
    updated_paths: set[str] = set()
    for rel in list_docs(root):
        data = (root / rel).read_bytes()
        sha = hashlib.sha1(data).hexdigest()
        cached = previous.get(rel)
        if cached and cached.get("sha1") == sha and not force:
            doc = dict(cached)
        else:
            doc = parse_text(rel, data.decode("utf-8", errors="replace"), repo_pattern)
            doc["sha1"], doc["size"] = sha, len(data)
            if not doc["date"]:
                doc["date"], doc["date_source"] = fallback_date(root, rel)
            if incremental:
                updated_paths.add(rel)
        doc["source"] = "session"
        docs.append(doc)

    spec_docs: List[Dict[str, Any]] = []
    if spec_root is not None:
        for rel in list_spec_docs(spec_root):
            data = (spec_root / rel).read_bytes()
            sha = hashlib.sha1(data).hexdigest()
            cached = previous_spec.get(rel)
            if cached and cached.get("sha1") == sha and not force:
                doc = dict(cached)
            else:
                doc = parse_text(rel, data.decode("utf-8", errors="replace"), repo_pattern)
                doc["sha1"], doc["size"] = sha, len(data)
                if not doc["date"]:
                    doc["date"], doc["date_source"] = fallback_date(spec_root, rel)
            doc["source"] = "spec"
            doc["archived"] = False
            doc["archive"] = None
            doc["is_child"] = False
            doc["children"] = []
            spec_docs.append(doc)

    names = {d["name"] for d in docs} | {d["name"] for d in spec_docs}
    children: Dict[str, List[str]] = {}
    for doc in docs:
        doc["links"] = sorted(r for r in doc.get("md_refs", []) if r in names and r != doc["name"])
        doc["aliases"] = aliases_for(doc, aliases) if isinstance(aliases, dict) else []
        rel = doc["path"].removeprefix(f"{ARCHIVE_DIR}/")
        doc["archive"] = manifest.get(rel, {"reason": None}) if doc["archived"] else None
        doc["is_child"] = "/" in rel
        if doc["is_child"]:
            folder = Path(doc["path"]).parent
            doc["parent"] = doc["parent"] or f"{folder.name}.md"
            children.setdefault(f"{folder}.md", []).append(doc["name"])
    for doc in docs:
        doc["children"] = children.get(doc["path"], [])
    for doc in spec_docs:
        doc["links"] = sorted(r for r in doc.get("md_refs", []) if r in names and r != doc["name"])
        doc["aliases"] = aliases_for(doc, aliases) if isinstance(aliases, dict) else []

    index = {
        "version": SCHEMA_VERSION,
        "repo_prefixes": repo_prefixes,
        "spec_dir": spec_dir_str,
        "docs": docs,
        "spec_docs": spec_docs,
    }
    if write:
        write_json_if_changed(root / INDEX_NAME, index)
    if warn_bloated and updated_paths:
        for doc in docs:
            if (doc["path"] in updated_paths and not doc["archived"] and not doc["is_child"]
                    and doc["size"] >= BLOAT_THRESHOLD_BYTES):
                print(
                    f"[hint] 主文件 {doc['name']} 已達 {doc['size'] / 1024:.1f} KB（≥ 30 KB），"
                    f"可考慮將舊輪次或查閱型內容抽至同名子資料夾 {Path(doc['name']).stem}/",
                    file=sys.stderr,
                )
    return index


# --------------------------------------------------------------------------- search

class ParsedQuery:
    def __init__(self, query: str) -> None:
        text = query
        self.uuids = [u.lower() for u in RE_UUID.findall(text)]
        text = RE_UUID.sub(" ", text)
        self.prs = sorted({int(n) for n in RE_QUERY_PR.findall(text)})
        text = RE_QUERY_PR.sub(" ", text)
        self.jira: List[str] = []
        for prefix, number in RE_QUERY_JIRA.findall(text):
            if prefix.upper() not in JIRA_BLOCKLIST:
                self.jira.append(f"{prefix.upper()}-{number}")
        text = RE_QUERY_JIRA.sub(" ", text) if self.jira else text
        self.dates = RE_QUERY_DATE.findall(text)
        text = RE_QUERY_DATE.sub(" ", text)
        tokens = [t for t in re.split(r"[\s,，、;；]+", text) if t]
        self.numbers = [int(t) for t in tokens if re.fullmatch(r"\d{3,6}", t)]
        self.words = [t.casefold() for t in tokens
                      if not re.fullmatch(r"\d{3,6}", t) and t.casefold() not in QUERY_STOPWORDS]
        # Raw tokens for the body fallback (keeps forms such as "demo-23456").
        self.raw = [t.casefold() for t in re.split(r"[\s,，、;；]+", query)
                    if t and t.casefold() not in QUERY_STOPWORDS]

    @property
    def empty(self) -> bool:
        return not (self.uuids or self.prs or self.jira or self.dates or self.numbers or self.words)


def score_doc(doc: Dict[str, Any], pq: ParsedQuery) -> Tuple[int, int, int, List[str]]:
    """Returns (score, hits, needed, matched fields)."""
    score, hits, need, why = 0, 0, 0, []
    pr_numbers = {p["number"] for p in doc["prs"]}
    jira_numbers = {int(k.split("-")[1]) for k in doc["jira"]}

    def hit(points: int, label: str) -> None:
        nonlocal score, hits
        score += points
        hits += 1
        if label not in why:
            why.append(label)

    for u in pq.uuids:
        need += 1
        if u in doc["chat_ids"]:
            hit(60, "chat id")
    # A key that appears in the file name or title means the document is *about* it, not just mentions it.
    name_title = f"{doc['name']} {doc['title']}".casefold()
    for n in pq.prs:
        need += 1
        if n in pr_numbers:
            hit(60 + (30 if str(n) in name_title else 0), "PR")
    for k in pq.jira:
        need += 1
        if k in doc["jira"]:
            hit(60 + (20 if k.casefold() in name_title else 0), "Jira")
        elif k in doc["jira_mentions"]:
            hit(15, "Jira(內文)")
    for d in pq.dates:
        need += 1
        if (doc["date"] or "").startswith(d):
            hit(25, "date")
    for n in pq.numbers:
        need += 1
        if n in pr_numbers or n in jira_numbers:
            hit(40 + (30 if str(n) in name_title else 0), "number")
    stem = doc["name"][:-3].casefold()
    title = doc["title"].casefold()
    summary = doc["summary"].casefold()
    aliases = [a.casefold() for a in doc.get("aliases", [])]
    keywords = [k.casefold() for k in doc.get("keywords", [])]
    headings = [h["title"].casefold() for h in doc["headings"]]
    for w in pq.words:
        need += 1
        best, label = 0, ""
        for points, name, matched in (
            (25, "alias", any(w in a for a in aliases)),
            (20, "filename", w in stem),
            (18, "keyword", any(w in k for k in keywords)),
            (15, "title", w in title),
            (10, "repo", any(w in r for r in doc["repos"])),
            (8, "heading", any(w in h for h in headings)),
            (4, "summary", w in summary),
        ):
            if matched and points > best:
                best, label = points, name
        if best:
            hit(best, label)
    return score, hits, need, why


def sort_key(item: Dict[str, Any]) -> Tuple[Any, ...]:
    return (-item["hits"], -item["score"], _neg_date(item["date"]), item["name"])


def _neg_date(value: Optional[str]) -> str:
    # Newest first: invert each digit so plain string sorting yields descending dates.
    return "".join(str(9 - int(c)) if c.isdigit() else c for c in (value or "0000-00-00"))


def search_index(docs: List[Dict[str, Any]], pq: ParsedQuery) -> List[Dict[str, Any]]:
    results = []
    for doc in docs:
        score, hits, need, why = score_doc(doc, pq)
        if hits:
            results.append({"doc": doc, "name": doc["name"], "date": doc["date"], "score": score,
                            "hits": hits, "need": need, "why": why})
    strict = [r for r in results if r["hits"] == r["need"]]
    return sorted(strict or results, key=sort_key)


def search_body(
    root: Path,
    docs: List[Dict[str, Any]],
    pq: ParsedQuery,
    spec_root: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    tokens = pq.raw
    if not tokens:
        return []
    results = []
    for doc in docs:
        text = doc_file(root, spec_root, doc).read_text(encoding="utf-8", errors="replace")
        lowered = text.casefold()
        if not all(t in lowered for t in tokens):
            continue
        first_line, preview = 0, ""
        for number, line in enumerate(text.splitlines(), 1):
            if tokens[0] in line.casefold():
                first_line, preview = number, clean_inline(line)[:BODY_PREVIEW]
                break
        count = sum(lowered.count(t) for t in tokens)
        results.append({"doc": doc, "name": doc["name"], "date": doc["date"], "score": count,
                        "hits": len(tokens), "need": len(tokens), "why": ["body"],
                        "line": first_line, "preview": preview})
    return sorted(results, key=sort_key)


def _search_pool(
    root: Path,
    pool: List[Dict[str, Any]],
    pq: ParsedQuery,
    spec_root: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    index_results = search_index(pool, pq)
    if any(r["hits"] == r["need"] for r in index_results):
        return index_results
    body_results = search_body(root, pool, pq, spec_root=spec_root)
    if not body_results:
        return index_results
    by_key = {(r["doc"].get("source", "session"), r["doc"]["path"]): dict(r) for r in index_results}
    merged: List[Dict[str, Any]] = []
    for body in body_results:
        key = (body["doc"].get("source", "session"), body["doc"]["path"])
        idx = by_key.pop(key, None)
        if idx:
            why = list(idx["why"])
            if "body" not in why:
                why.append("body")
            merged.append({
                "doc": body["doc"], "name": body["name"], "date": body["date"],
                "score": idx["score"] + body["score"],
                "hits": body["hits"], "need": body["need"], "why": why,
                "line": body["line"], "preview": body["preview"],
            })
        else:
            merged.append(body)
    full = sorted(merged, key=sort_key)
    partial = sorted(by_key.values(), key=sort_key)
    return full + partial


def run_search(
    root: Path,
    docs: List[Dict[str, Any]],
    pq: ParsedQuery,
    args: Any,
    spec_docs: Optional[List[Dict[str, Any]]] = None,
    spec_root: Optional[Path] = None,
) -> Tuple[List[Dict[str, Any]], str]:
    live = [d for d in docs if not d["archived"]]
    archived = [d for d in docs if d["archived"]]
    extra_spec = list(spec_docs or []) if getattr(args, "include_spec", False) else []
    if args.archived_only:
        pool, fallback = archived, []
    elif args.include_archived:
        pool, fallback = docs + extra_spec, []
    else:
        pool, fallback = live + extra_spec, archived
    results = _search_pool(root, pool, pq, spec_root=spec_root)
    note = ""
    if not results and fallback:
        results = _search_pool(root, fallback, pq, spec_root=spec_root)
        if results:
            note = "沒有在現行文件找到，以下結果來自封存（_archive）"
    return results, note


# --------------------------------------------------------------------------- output

def human_size(size: Optional[int]) -> str:
    if size is None:
        return ""
    return f"{size / 1024:.1f} KB" if size >= 1024 else f"{size} B"


def describe(item: Dict[str, Any], root: Path, position: int, spec_root: Optional[Path] = None) -> str:
    doc = item["doc"]
    is_spec = doc.get("source") == "spec"
    tags = list(doc["jira"]) + [f"PR#{p['number']}" for p in doc["prs"]]
    flag = "  [spec]" if is_spec else ("  [archived]" if doc["archived"] else "")
    size = human_size(doc.get("size"))
    display = f"{SPEC_PREFIX}{doc['path']}" if is_spec else (doc["path"] if doc.get("is_child") else doc["name"])
    lines = [f"{position}. {doc['date'] or '????-??-??'}  {display}{flag}" + (f"  ({size})" if size else ""),
             f"   {doc['title']}"]
    detail = " · ".join(x for x in (" ".join(tags[:6]), ("repos " + ", ".join(doc["repos"][:3])) if doc["repos"] else "",
                                    "比對: " + ", ".join(item["why"])) if x)
    lines.append(f"   {detail}")
    if doc.get("status"):
        lines.append(f"   狀態: {doc['status'][:100]}")
    if doc.get("note"):
        lines.append(f"   說明: {doc['note'][:120]}")
    if doc.get("parent"):
        lines.append(f"   主文件: {doc['parent']}")
    if doc.get("children"):
        lines.append(f"   子文件 {len(doc['children'])} 份（{doc['name'][:-3]}/）：" + "、".join(doc["children"][:6]))
    if item.get("line"):
        lines.append(f"   L{item['line']}: {item['preview']}")
    if doc["archived"] and doc.get("archive") and doc["archive"].get("reason"):
        extra = f"（取代者: {doc['archive']['superseded_by']}）" if doc["archive"].get("superseded_by") else ""
        lines.append(f"   封存原因: {doc['archive']['reason']}{extra}")
    lines.append(f"   {doc_file(root, spec_root, doc)}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- resolve / read

def resolve_ref(
    root: Path,
    docs: List[Dict[str, Any]],
    ref: str,
    spec_docs: Optional[List[Dict[str, Any]]] = None,
    spec_root: Optional[Path] = None,
    include_spec: bool = False,
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """Returns (doc, candidates). doc is None when nothing or several candidates match."""
    by_path = {d["path"]: d for d in docs}
    spec_by_path = {d["path"]: d for d in (spec_docs or [])}
    p = Path(ref).expanduser()
    if p.is_absolute() and p.is_file():
        rel = is_path_within(p, root)
        if rel and rel in by_path:
            return by_path[rel], []
        if spec_root is not None:
            srel = is_path_within(p, spec_root)
            if srel and srel in spec_by_path:
                return spec_by_path[srel], []
    if ref.startswith(SPEC_PREFIX) and spec_by_path:
        sub = ref[len(SPEC_PREFIX):]
        for candidate in (sub, sub + ".md"):
            if candidate in spec_by_path:
                return spec_by_path[candidate], []
    for candidate in (ref, ref + ".md", f"{ARCHIVE_DIR}/{ref}", f"{ARCHIVE_DIR}/{ref}.md"):
        if candidate in by_path:
            return by_path[candidate], []
    if include_spec and spec_by_path:
        for candidate in (ref, ref + ".md"):
            if candidate in spec_by_path:
                return spec_by_path[candidate], []
    pool_named = docs + (list(spec_docs or []) if include_spec else [])
    named = [d for d in pool_named if d["name"] in (ref, ref + ".md")]
    if len(named) == 1:
        return named[0], []

    class Args:
        include_archived = False
        archived_only = False

    Args.include_spec = include_spec
    results, _ = run_search(root, docs, ParsedQuery(ref), Args, spec_docs=spec_docs, spec_root=spec_root)
    if not results:
        return None, []
    if len(results) == 1:
        return results[0]["doc"], []
    first, second = results[0], results[1]
    if first["hits"] > second["hits"] or first["score"] >= 2 * second["score"]:
        return first["doc"], []
    return None, results[:5]


def need_doc(
    root: Path,
    docs: List[Dict[str, Any]],
    ref: str,
    spec_docs: Optional[List[Dict[str, Any]]] = None,
    spec_root: Optional[Path] = None,
    include_spec: bool = False,
) -> Dict[str, Any]:
    doc, candidates = resolve_ref(root, docs, ref, spec_docs=spec_docs, spec_root=spec_root, include_spec=include_spec)
    if doc:
        return doc
    if candidates:
        print("多份文件符合，請指定其中一份（檔名或更具體的查詢）：", file=sys.stderr)
        for i, item in enumerate(candidates, 1):
            print(describe(item, root, i, spec_root=spec_root), file=sys.stderr)
        sys.exit(3)
    die(f"找不到符合的 session 文件: {ref}", 1)
    raise SystemExit(1)


def section_bounds(headings: List[Dict[str, Any]], total: int) -> List[Tuple[Dict[str, Any], int, int]]:
    bounds = []
    for i, h in enumerate(headings):
        end = total
        for nxt in headings[i + 1:]:
            if nxt["level"] <= h["level"]:
                end = nxt["line"] - 1
                break
        bounds.append((h, h["line"], end))
    return bounds


# --------------------------------------------------------------------------- commands

def cmd_build(args: Any) -> int:
    root = docs_root(args.dir)
    spec_root = spec_root_for(root, args.spec_dir)
    index = refresh(root, write=True, force=args.force, warn_bloated=True, spec_root=spec_root)
    live = sum(1 for d in index["docs"] if not d["archived"])
    spec_count = len(index.get("spec_docs", []))
    spec_part = f"，spec {spec_count} 份" if spec_count else ""
    print(f"索引已更新：{len(index['docs'])} 份文件（現行 {live}，封存 {len(index['docs']) - live}{spec_part}）→ {root / INDEX_NAME}")
    return 0


def cmd_find(args: Any) -> int:
    root = docs_root(args.dir)
    spec_root = spec_root_for(root, args.spec_dir)
    pq = ParsedQuery(" ".join(args.query))
    if pq.empty:
        die("查詢是空的", 2)
    index = refresh(root, write=not args.no_refresh, spec_root=spec_root)
    results, note = run_search(
        root, index["docs"], pq, args,
        spec_docs=index.get("spec_docs", []), spec_root=spec_root,
    )
    if not results:
        hint = "可以換個關鍵字，或加上 --include-archived" + ("" if args.include_spec else " / --include-spec")
        print(f"找不到符合的 session 文件。{hint}。")
        return 1
    shown = results[: args.limit]
    if args.json:
        print(json.dumps({"note": note, "total": len(results), "results": [
            {"path": str(doc_file(root, spec_root, r["doc"])), "name": r["name"], "date": r["date"],
             "title": r["doc"]["title"], "source": r["doc"].get("source", "session"),
             "jira": r["doc"]["jira"], "prs": r["doc"]["prs"], "archived": r["doc"]["archived"],
             "size": r["doc"]["size"], "note": r["doc"]["note"], "keywords": r["doc"].get("keywords", []),
             "parent": r["doc"]["parent"], "children": r["doc"]["children"],
             "score": r["score"], "match": r["why"]} for r in shown]}, ensure_ascii=False, indent=1))
        return 0
    if note:
        print(f"注意：{note}")
    print(f"找到 {len(results)} 筆，顯示前 {len(shown)} 筆（依相關度，其次新到舊）：")
    for i, item in enumerate(shown, 1):
        print(describe(item, root, i, spec_root=spec_root))
    return 0


def cmd_outline(args: Any) -> int:
    root = docs_root(args.dir)
    spec_root = spec_root_for(root, args.spec_dir)
    index = refresh(root, write=not args.no_refresh, spec_root=spec_root)
    doc = need_doc(
        root, index["docs"], args.ref,
        spec_docs=index.get("spec_docs", []), spec_root=spec_root, include_spec=args.include_spec,
    )
    path = doc_file(root, spec_root, doc)
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    print(f"{doc['title']}  ({path}, {len(lines)} 行)")
    for number, (h, start, end) in enumerate(section_bounds(parse_headings(lines), len(lines)), 1):
        print(f"{number:>3}. L{start}-L{end} ({end - start + 1} 行) {'  ' * (h['level'] - 1)}{'#' * h['level']} {h['title']}")
    return 0


def cmd_read(args: Any) -> int:
    root = docs_root(args.dir)
    spec_root = spec_root_for(root, args.spec_dir)
    index = refresh(root, write=not args.no_refresh, spec_root=spec_root)
    doc = need_doc(
        root, index["docs"], args.ref,
        spec_docs=index.get("spec_docs", []), spec_root=spec_root, include_spec=args.include_spec,
    )
    path = doc_file(root, spec_root, doc)
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    ranges: List[Tuple[int, int, str]] = []
    if args.lines:
        m = re.fullmatch(r"(\d+)-(\d+)", args.lines)
        if not m or int(m.group(1)) < 1 or int(m.group(2)) < int(m.group(1)):
            die("--lines 格式應為 A-B（例如 10-40）", 2)
        ranges.append((int(m.group(1)), min(int(m.group(2)), len(lines)), "lines"))
    elif args.section:
        bounds = section_bounds(parse_headings(lines), len(lines))
        key = args.section.casefold()
        if re.fullmatch(r"#\d+", args.section):
            index_num = int(args.section[1:])
            matches = [bounds[index_num - 1]] if 1 <= index_num <= len(bounds) else []
        else:
            matches = [b for b in bounds if key in b[0]["title"].casefold()]
        if not matches:
            die(f"找不到章節「{args.section}」，可先用 outline 查看章節", 1)
        if len(matches) > 1 and not (args.all or args.first):
            print(f"「{args.section}」符合 {len(matches)} 個章節，請用更精確的名稱、#編號，或加 --first / --all：", file=sys.stderr)
            for h, start, end in matches:
                print(f"  L{start}-L{end} {'#' * h['level']} {h['title']}", file=sys.stderr)
            return 3
        if args.first:
            matches = matches[:1]
        ranges = [(start, end, h["title"]) for h, start, end in matches]
    else:
        ranges.append((1, len(lines), "all"))

    display_path = f"{SPEC_PREFIX}{doc['path']}" if doc.get("source") == "spec" else doc["path"]
    budget = args.max_chars
    for start, end, label in ranges:
        info = f"{display_path} L{start}-L{end}"
        if label not in ("all", "lines"):
            info += f" § {label}"
        print(f"<!-- {info} -->")
        chunk = "\n".join(lines[start - 1:end])
        if len(chunk) > budget:
            print(chunk[:budget])
            print(f"\n<!-- 已截斷：輸出超過 {args.max_chars} 字元。用 outline 找章節，再用 --section 或 --lines 讀取需要的部分 -->")
            break
        print(chunk)
        budget -= len(chunk)
    if doc.get("source") != "spec" and not doc["archived"]:
        maybe_emit_spec_hint(doc, index["docs"], track=not args.no_track)
    return 0


# --------------------------------------------------------------------------- spec hints (Rule of Two)

def state_dir() -> Path:
    configured = os.environ.get(ENV_STATE_DIR)
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".local" / "state" / "session-docs"


def _parse_iso_dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def load_spec_hints(sdir: Optional[Path] = None) -> Dict[str, Any]:
    path = (sdir or state_dir()) / SPEC_HINTS_NAME
    data = read_json(path, {})
    return data.get("entries", {}) if isinstance(data, dict) and isinstance(data.get("entries"), dict) else {}


def update_spec_hint(key: str, entry: Optional[Dict[str, Any]], sdir: Optional[Path] = None) -> bool:
    directory = sdir or state_dir()
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = directory / SPEC_HINTS_NAME
    lock_fd = os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(lock_fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        entries = load_spec_hints(directory)
        if entry is None:
            if key not in entries:
                return False
            del entries[key]
        else:
            entries[key] = entry
        payload = json.dumps({"version": 1, "entries": entries}, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
        fd, tmp = tempfile.mkstemp(dir=str(directory), prefix=".spec-hints-")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    return True


def load_read_history(sdir: Optional[Path] = None) -> List[Dict[str, Any]]:
    path = (sdir or state_dir()) / READ_HISTORY_NAME
    rows: List[Dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        return []
    return rows


def append_read_history(entry: Dict[str, Any], sdir: Optional[Path] = None) -> None:
    directory = sdir or state_dir()
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = directory / READ_HISTORY_NAME
    lock_fd = os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(lock_fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")


def current_read_context() -> Dict[str, str]:
    cwd = os.getcwd()
    branch = ""
    try:
        out = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=2,
        )
        if out.returncode == 0:
            branch = out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    jiras = jira_keys(branch) if branch else []
    return {"cwd": cwd, "branch": branch, "jira": jiras[0] if jiras else ""}


def canonical_session_doc(doc: Dict[str, Any], docs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Attribute child reads and hints to their live main document when present."""
    if doc.get("is_child"):
        parent_name = f"{Path(doc['path']).parent.name}.md"
        for candidate in docs:
            if not candidate["archived"] and candidate["path"] == parent_name:
                return candidate
    return doc


def is_finished_status(status: str) -> bool:
    return bool(RE_FINISHED_STATUS.search(status)) and not bool(RE_ACTIVE_STATUS.search(status))


def doc_is_mature(doc: Dict[str, Any], today: Optional[date] = None) -> bool:
    today = today or date.today()
    if is_finished_status(doc.get("status", "")):
        return True
    if doc.get("date"):
        try:
            doc_date = date.fromisoformat(doc["date"])
        except ValueError:
            return False
        return (today - doc_date).days >= MATURE_DOC_DAYS
    return False


def context_switched(prev: Dict[str, Any], curr: Dict[str, str], now: datetime) -> Optional[str]:
    prev_jira, curr_jira = prev.get("jira") or "", curr.get("jira") or ""
    if prev_jira and curr_jira and prev_jira != curr_jira:
        return f"切換任務（{prev_jira} → {curr_jira}）"
    prev_branch, curr_branch = prev.get("branch") or "", curr.get("branch") or ""
    if (prev_branch and curr_branch and prev_branch != curr_branch
            and prev_branch not in DEFAULT_BRANCHES and curr_branch not in DEFAULT_BRANCHES):
        return f"切換分支（{prev_branch} → {curr_branch}）"
    prev_cwd, curr_cwd = prev.get("cwd") or "", curr.get("cwd") or ""
    if prev_cwd and curr_cwd and prev_cwd != curr_cwd:
        return "不同工作目錄跨任務重讀"
    prev_dt = _parse_iso_dt(prev.get("ts"))
    if prev_dt is not None and (now - prev_dt).days >= CONTEXT_GAP_DAYS:
        return f"相隔 {(now - prev_dt).days} 天再次讀取"
    return None


def cross_doc_referrers(target: Dict[str, Any], docs: List[Dict[str, Any]]) -> List[str]:
    """Live sessions from distinct tasks/Jira keys that reference `target`."""
    target_jiras = set(target.get("jira", []))
    topic_prefix = f"{Path(target['name']).stem}/"
    seen_contexts: set[str] = set()
    referrers: List[str] = []
    for d in docs:
        if d["archived"] or d["path"] == target["path"] or d["path"].startswith(topic_prefix):
            continue
        if target["name"] not in d.get("links", []):
            continue
        other_jiras = [k for k in d.get("jira", []) if k not in target_jiras]
        if d.get("jira") and not other_jiras:
            continue
        ctx = other_jiras[0] if other_jiras else (d.get("parent") or d["path"])
        if ctx not in seen_contexts:
            seen_contexts.add(ctx)
            referrers.append(d["name"])
    return referrers


def evaluate_spec_hint(
    target: Dict[str, Any],
    docs: List[Dict[str, Any]],
    history: List[Dict[str, Any]],
    hints: Dict[str, Any],
    ctx: Dict[str, str],
    now: datetime,
) -> Optional[str]:
    if target["archived"] or target.get("source") == "spec":
        return None
    if target["path"] in hints and hints[target["path"]].get("status") in ("dismissed", "promoted"):
        return None
    if not doc_is_mature(target, now.date()):
        return None
    for prev in reversed(history):
        if prev.get("doc") != target["path"]:
            continue
        reason = context_switched(prev, ctx, now)
        if reason:
            return reason
    refs = cross_doc_referrers(target, docs)
    if len(refs) >= 2:
        return f"已被 {len(refs)} 份不同任務文件引用（{'、'.join(refs[:2])}）"
    return None


def maybe_emit_spec_hint(doc: Dict[str, Any], docs: List[Dict[str, Any]], track: bool = True) -> None:
    target = canonical_session_doc(doc, docs)
    sdir = state_dir()
    now = datetime.now(timezone.utc)
    ctx = current_read_context()
    hints = load_spec_hints(sdir)
    history = load_read_history(sdir)
    reason = evaluate_spec_hint(target, docs, history, hints, ctx, now)
    if reason:
        print(
            f"[hint] {target['path']} 符合第二次規則（{reason}），"
            f"回答完問題後可順口詢問是否濃縮成規格文件；"
            f"若不需再提醒可執行：session_docs.py spec-hint dismiss {target['path']}",
            file=sys.stderr,
        )
    if track:
        try:
            append_read_history({"ts": now.isoformat(), "doc": target["path"], **ctx}, sdir)
        except OSError:
            pass


def cmd_spec_hint(args: Any) -> int:
    root = docs_root(args.dir)
    spec_root = spec_root_for(root, args.spec_dir)
    sdir = state_dir()
    index = refresh(root, write=not args.no_refresh, spec_root=spec_root)
    docs = index["docs"]
    hints = load_spec_hints(sdir)

    if args.action == "list":
        today = date.today()
        ref_candidates = []
        for doc in docs:
            if doc["archived"] or doc["is_child"] or doc["path"] in hints:
                continue
            if not doc_is_mature(doc, today):
                continue
            refs = cross_doc_referrers(doc, docs)
            if len(refs) >= 2:
                ref_candidates.append({"path": doc["path"], "title": doc["title"], "referrers": refs})
        if args.json:
            print(json.dumps({"entries": hints, "cross_ref_candidates": ref_candidates}, ensure_ascii=False, indent=1))
            return 0
        if not hints and not ref_candidates:
            print("目前沒有已標記的 spec-hint 項目，也沒有達跨文件引用門檻的候選。")
            return 0
        if hints:
            print("已標記項目：")
            for path, info in sorted(hints.items()):
                extra = f" → {info['spec']}" if info.get("spec") else ""
                print(f"  - [{info.get('status')}] {path}{extra} ({info.get('updated_at', '-')})")
        if ref_candidates:
            print("達跨文件引用門檻的候選（≥ 2 份不同任務引用）：")
            for c in ref_candidates:
                print(f"  - {c['path']}（被 {'、'.join(c['referrers'][:3])} 引用）")
        return 0

    if not args.ref:
        die(f"spec-hint {args.action} 需要指定文件 REF", 2)

    if args.action == "reset":
        key = args.ref if args.ref in hints else None
        if key is None:
            doc, _ = resolve_ref(root, docs, args.ref)
            if doc:
                key = canonical_session_doc(doc, docs)["path"]
        try:
            removed = key is not None and update_spec_hint(key, None, sdir)
        except OSError as exc:
            die(f"無法寫入 spec-hints 狀態檔: {exc}", 2)
        if not removed:
            print(f"沒有找到 {args.ref} 的 spec-hint 標記。")
            return 1
        print(f"已清除 spec-hint 標記：{key}")
        return 0

    doc = need_doc(root, docs, args.ref)
    target = canonical_session_doc(doc, docs)
    if args.action == "promoted" and not args.spec:
        die("spec-hint promoted 需要 --spec 指定對應的 spec 路徑", 2)
    status = "dismissed" if args.action == "dismiss" else args.action
    entry = {
        "status": status,
        "updated_at": date.today().isoformat(),
        "spec": args.spec if args.action == "promoted" else None,
    }
    try:
        update_spec_hint(target["path"], entry, sdir)
    except OSError as exc:
        die(f"無法寫入 spec-hints 狀態檔: {exc}", 2)
    extra = f" → {args.spec}" if args.action == "promoted" else ""
    print(f"已標記為 {status}：{target['path']}{extra}")
    return 0


# --------------------------------------------------------------------------- archive

# Only the date prefix is stripped. Prefixes such as `_project_b-` / `_project_c-` name the project the
# analysis was done in (two parallel analyses), not a version, so they must not make documents "equal".
SLUG_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}-")


def slug_of(name: str) -> str:
    return SLUG_PREFIX.sub("", name[:-3] if name.endswith(".md") else name).casefold()


def session_link_roots(root: Path) -> List[str]:
    """Recognize configured absolute links and legacy docs/sessions links."""
    return sorted({root.absolute().as_posix(), root.resolve().as_posix(), "docs/sessions"})


def candidates(root: Path, docs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    found: Dict[str, Dict[str, Any]] = {}
    rank = {"high": 3, "medium": 2, "low": 1}

    def add(path: str, confidence: str, reason: str, target: Optional[str] = None) -> None:
        if path not in found or rank[confidence] > rank[found[path]["confidence"]]:
            found[path] = {"path": path, "confidence": confidence, "reason": reason, "superseded_by": target}

    live = [d for d in docs if not d["archived"]]
    live_names = {d["name"] for d in live}

    # 1. Save scripts whose target document already exists (derived artifacts).
    link_roots = "|".join(re.escape(prefix) for prefix in session_link_roots(root))
    for script in sorted(root.glob("*.sh")):
        text = script.read_text(encoding="utf-8", errors="replace")
        for target in re.findall(rf"(?:{link_roots})/([^'\"\n]+?\.md)(?=['\"\s]|$)", text):
            if "tee" in text and target in live_names:
                add(script.name, "high", f"儲存腳本；目標文件已存在：{target}", target)

    # 2. Documents that say they were superseded, or that name the one they supersede.
    for doc in live:
        for line in (root / doc["path"]).read_text(encoding="utf-8", errors="replace").splitlines():
            refs = [r for r in RE_MD_REF.findall(line) if r != doc["name"] and r in live_names]
            if not refs:
                continue
            if re.search(r"已被|被.{0,12}取代|superseded by", line, re.I) and not re.search(r"原為", line):
                add(doc["path"], "medium", f"文件自述已被取代：{clean_inline(line)[:90]}", refs[0])
            elif re.search(r"取代了?|supersedes|併入此|合併了", line, re.I) and not re.search(r"原為", line):
                add(refs[0], "medium", f"{doc['name']} 自述取代它：{clean_inline(line)[:90]}", doc["path"])

    # 3. Same normalized slug: the older document may be a duplicate.
    by_slug: Dict[str, List[Dict[str, Any]]] = {}
    for doc in live:
        slug = Path(doc["path"]).parent / slug_of(doc["name"])
        by_slug.setdefault(str(slug), []).append(doc)
    for slug, group in by_slug.items():
        if len(group) > 1:
            ordered = sorted(group, key=lambda d: (d["date"] or "", d["name"]))
            newest = ordered[-1]
            for older in ordered[:-1]:
                add(older["path"], "low", f"與 {newest['name']} 主題相同（slug「{slug}」），可能是舊版", newest["path"])
    return sorted(found.values(), key=lambda c: (-rank[c["confidence"]], c["path"]))


def cmd_candidates(args: Any) -> int:
    root = docs_root(args.dir)
    spec_root = spec_root_for(root, args.spec_dir)
    items = candidates(root, refresh(root, write=not args.no_refresh, spec_root=spec_root)["docs"])
    if args.json:
        print(json.dumps(items, ensure_ascii=False, indent=1))
        return 0
    if not items:
        print("沒有發現建議封存的項目。")
        return 0
    print("以下只是候選，不會自動搬移；確認後請用 archive 指令：")
    for c in items:
        target = f"  → 取代者/對應：{c['superseded_by']}" if c["superseded_by"] else ""
        print(f"[{c['confidence']}] {c['path']}\n      {c['reason']}{target}")
    return 0


def inbound_refs(root: Path, name: str, skip_folder: Optional[str] = None) -> List[Path]:
    """Documents that mention `name`; documents inside `skip_folder` move together with it and are skipped."""
    hits = []
    for rel in list_docs(root):
        if rel == name or (skip_folder and rel.startswith(f"{skip_folder}/")):
            continue
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if Path(name).name in text or (skip_folder and f"{skip_folder}/" in text):
            hits.append(root / rel)
    return hits


def cmd_archive(args: Any) -> int:
    root = docs_root(args.dir)
    spec_root = spec_root_for(root, args.spec_dir)
    index = refresh(root, write=not args.no_refresh, spec_root=spec_root)
    docs = index["docs"]
    ref_name = Path(args.ref).name
    if args.ref == ref_name and not ref_name.endswith(".md") and (root / ref_name).is_file():
        if ref_name in {INDEX_NAME, ALIASES_NAME, CONFIG_NAME, MANIFEST_NAME} or ref_name.startswith("."):
            die(f"不可封存系統或索引檔案: {ref_name}", 2)
        doc_path = ref_name  # non-Markdown derived file (for example a save script)
    else:
        doc = need_doc(root, docs, args.ref, spec_docs=index["spec_docs"], spec_root=spec_root)
        if doc["source"] == "spec":
            die(f"不可封存 spec 文件: {args.ref}", 2)
        if doc["archived"]:
            die(f"{doc['path']} 已經在封存區", 2)
        doc_path = doc["path"]
    source = root / doc_path
    if spec_root is not None and is_path_within(source, spec_root):
        die(f"不可封存 spec 文件: {args.ref}", 2)
    archive = root / ARCHIVE_DIR
    topic = source.stem if doc_path.endswith(".md") and "/" not in doc_path else None
    children = [d["path"] for d in docs if topic and not d["archived"] and d["path"].startswith(f"{topic}/")]
    moves = [doc_path]
    if children:
        # A previously archived child may already occupy the destination folder.
        if (archive / topic).is_dir():
            moves.extend(str(p.relative_to(root)) for p in (root / topic).iterdir())
        else:
            moves.append(topic)
    for rel in moves:
        target = archive / rel
        if archive.is_symlink() or target.parent.is_symlink() or target.is_symlink() or target.exists():
            die(f"封存路徑衝突: {target}", 2)
        if target.parent.exists() and not target.parent.is_dir():
            die(f"封存路徑不是資料夾: {target.parent}", 2)
    superseded = None
    if args.superseded_by:
        other, _ = resolve_ref(root, docs, args.superseded_by)
        if not other:
            die(f"--superseded-by 找不到對應文件: {args.superseded_by}", 1)
        superseded = other["path"]
    refs = inbound_refs(root, doc_path, topic if children else None)
    print(("執行" if args.yes else "預覽（dry-run；加 --yes 才會執行）") + f"：{doc_path} → {ARCHIVE_DIR}/{doc_path}")
    if children:
        print(f"  同時搬移子文件資料夾 {topic}/（{len(children)} 份）")
    print(f"  原因：{args.reason}" + (f"；取代者：{superseded}" if superseded else ""))
    if refs:
        print(f"  其他文件提到此檔名（{len(refs)} 份）：")
        for ref in refs:
            print(f"    - {ref.relative_to(root)}")
        print("  搬移後這些連結需要更新；可加 --update-links 自動改寫完整路徑。")
    if not args.yes:
        return 0

    entries = load_manifest(root)
    for rel in moves:
        (archive / rel).parent.mkdir(parents=True, exist_ok=True)
        tracked = git(root, "ls-files", "--error-unmatch", "--", rel) is not None
        if not (tracked and git(root, "mv", "--", rel, f"{ARCHIVE_DIR}/{rel}") is not None):
            os.rename(root / rel, archive / rel)
    if children and (root / topic).is_dir():
        (root / topic).rmdir()
    for rel in [doc_path] + children:
        entries[rel] = {"archived_at": date.today().isoformat(), "reason": args.reason,
                        "superseded_by": superseded if rel == doc_path else doc_path}
    save_manifest(root, entries)
    if args.update_links:
        link_paths = [doc_path]
        if children:
            link_paths.append(f"{topic}/")
        for ref in refs:
            text = ref.read_text(encoding="utf-8")
            new_text = text
            for prefix in session_link_roots(root):
                for path in link_paths:
                    new_text = new_text.replace(f"{prefix}/{path}", f"{prefix}/{ARCHIVE_DIR}/{path}")
            if new_text != text:
                ref.write_text(new_text, encoding="utf-8")
                print(f"  已更新連結：{ref.relative_to(root)}")
    refresh(root, write=True, spec_root=spec_root)
    print("完成。已移動、寫入 manifest 並更新索引。")
    return 0


# --------------------------------------------------------------------------- cli

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="session_docs.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", help=f"sessions directory (defaults to ${ENV_DIR})")
    parser.add_argument("--spec-dir", help=f"spec directory (defaults to ${ENV_SPEC_DIR} or sibling spec/)")
    parser.add_argument("--no-refresh", action="store_true", help="do not write index.json while searching")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("build", help="rebuild or refresh the index")
    p.add_argument("--force", action="store_true", help="re-parse every document")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("find", help="locate documents")
    p.add_argument("query", nargs="+")
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--include-archived", action="store_true")
    p.add_argument("--archived-only", action="store_true")
    p.add_argument("--include-spec", action="store_true", help="also search specs")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_find)

    p = sub.add_parser("outline", help="list headings with line ranges")
    p.add_argument("ref")
    p.add_argument("--include-spec", action="store_true", help="also search specs")
    p.set_defaults(func=cmd_outline)

    p = sub.add_parser("read", help="print a document or one section")
    p.add_argument("ref")
    p.add_argument("--section", help="heading text (substring) or #N from outline")
    p.add_argument("--first", action="store_true", help="when several sections match, read the first")
    p.add_argument("--all", action="store_true", help="when several sections match, read all of them")
    p.add_argument("--lines", help="line range A-B")
    p.add_argument("--max-chars", type=int, default=40000)
    p.add_argument("--include-spec", action="store_true", help="also search specs")
    p.add_argument("--no-track", action="store_true", help="do not record this read in local state")
    p.set_defaults(func=cmd_read)

    p = sub.add_parser("spec-hint", help="manage Rule-of-Two spec promotion reminders")
    p.add_argument("action", choices=("list", "dismiss", "promoted", "reset"))
    p.add_argument("ref", nargs="?")
    p.add_argument("--spec", help="target spec path (required for promoted)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_spec_hint)

    p = sub.add_parser("archive-candidates", help="propose documents that look archivable")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_candidates)

    p = sub.add_parser("archive", help="move a document into _archive/ (dry-run unless --yes)")
    p.add_argument("ref")
    p.add_argument("--reason", required=True)
    p.add_argument("--superseded-by")
    p.add_argument("--update-links", action="store_true")
    p.add_argument("--yes", action="store_true", help="actually move the file")
    p.set_defaults(func=cmd_archive)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    sys.exit(main())
