#!/usr/bin/env python3
"""Cross-agent SQLite FTS5 (trigram) memory, ADR & session index/reader for xmem.

Zero third-party dependencies (pure Python 3 stdlib + built-in SQLite 3.34+ FTS5).
Indexes and reads across 4 tiers:
  Tier 0 (memo)   : ~/.config/magpie/shared-memory/{PROFILE.md,MEMO.md,projects/*.md}
  Tier 1 (adr)    : /Volumes/Other/Code/<repo>/{AGENTS.md,CLAUDE.md,GEMINI.md,README.md,docs/**/*.md,.agents/skills/*/SKILL.md}
  Tier 2 (memory) : ~/.codex/memories/{memory_summary.md,MEMORY.md}
  Tier 3 (history): agy / codex / pi / claude sessions, Codex rollout_summaries, Obsidian Vault
"""

from __future__ import annotations

from collections import Counter
import datetime as dt
import glob
import json
import os
import re
import sqlite3
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Iterable, Optional

HOME = Path.home()
CODE_ROOT = Path("/Volumes/Other/Code")
CACHE_DIR = Path(os.environ.get("XMEM_CACHE_DIR") or (HOME / ".cache" / "xmem"))
DB_PATH = CACHE_DIR / "fts.sqlite"
STAMP_PATH = CACHE_DIR / ".last_sync"
SYNC_TTL_SEC = 20.0
SHARED_MEM_DIR = Path(os.environ.get("XMEM_SHARED_MEM_DIR") or (HOME / ".config" / "magpie" / "shared-memory"))
SHARED_PROFILE_PATH = SHARED_MEM_DIR / "PROFILE.md"
SHARED_MEMO_PATH = SHARED_MEM_DIR / "MEMO.md"
SHARED_PROJECTS_DIR = SHARED_MEM_DIR / "projects"
OBSIDIAN_VAULT_DIR = HOME / "Library" / "Mobile Documents" / "iCloud~md~obsidian" / "Documents" / "Vault"

WARN_MEMO_MD_BYTES = 40 * 1024
WARN_PROJECT_MD_BYTES = 20 * 1024

RE_USER_REQ = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
RE_UUID_TAIL = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)
RE_CODE_REPO = re.compile(r"/Volumes/Other/[Cc]ode/([A-Za-z0-9._-]+)")
SKIP_CODE_DIRS = {".git", "node_modules", "target", ".next", "dist", "build", "third_party", "__pycache__", ".venv"}
RESERVED_NON_REPO_TAGS = {"global", "homelab", "homelab-scripts", "system", "code", "other"}
VALID_CROSS_SOURCES = frozenset({"all", "memo", "adr", "memory", "vault", "rollout", "agy", "codex", "pi", "claude"})
MARKDOWN_CROSS_SOURCES = frozenset({"memo", "adr", "memory", "vault", "rollout"})


class NonMarkdownTargetError(ValueError):
    """Raised when Markdown-only flags (--toc / --section) target a conversation transcript."""


class SectionSelectionError(LookupError):
    """Raised when a Markdown section index or heading keyword matches nothing or is out of range."""


def estimate_tokens(chars: int) -> int:
    """Rough mixed CJK/English token estimate (~2.5 chars/token conservative)."""
    return max(1, int(chars / 2.5)) if chars > 0 else 0


def _check_shared_mem_budget(path: Path, size_bytes: Optional[int] = None) -> Optional[tuple[int, str]]:
    try:
        rp = path.resolve()
        mem_root = SHARED_MEM_DIR.resolve()
        rp.relative_to(mem_root)
    except (OSError, ValueError):
        return None
    if rp == SHARED_MEMO_PATH.resolve():
        cap = WARN_MEMO_MD_BYTES
    elif rp == SHARED_PROFILE_PATH.resolve() or rp.parent == SHARED_PROJECTS_DIR.resolve():
        cap = WARN_PROJECT_MD_BYTES
    else:
        return None
    try:
        sz = int(size_bytes) if size_bytes is not None else path.stat().st_size
    except OSError:
        return None
    if sz > cap:
        return cap, f"[OVER BUDGET > {cap // 1024}KB: 建议归并同类节或下沉至仓内 ADR]"
    return None

_KNOWN_REPOS_CACHE: Optional[list[str]] = None


def _known_repos() -> list[str]:
    global _KNOWN_REPOS_CACHE
    if _KNOWN_REPOS_CACHE is not None:
        return _KNOWN_REPOS_CACHE
    names: dict[str, str] = {}
    if CODE_ROOT.is_dir():
        try:
            for entry in CODE_ROOT.iterdir():
                if entry.is_dir() and not entry.name.startswith(".") and not entry.name.startswith("macos-audit-"):
                    names[entry.name.lower()] = entry.name
        except OSError:
            pass
    if SHARED_PROJECTS_DIR.is_dir():
        try:
            for fp in SHARED_PROJECTS_DIR.glob("*.md"):
                if fp.is_file() and not fp.name.startswith("."):
                    names.setdefault(fp.stem.lower(), fp.stem)
        except OSError:
            pass
    _KNOWN_REPOS_CACHE = sorted(names.values(), key=len, reverse=True)
    return _KNOWN_REPOS_CACHE


def _connect_db(*, readonly: bool = False) -> sqlite3.Connection:
    if readonly and DB_PATH.exists():
        return sqlite3.connect(str(DB_PATH), timeout=15.0)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB_PATH), timeout=15.0)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS files_meta (
            path TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            doc_id TEXT NOT NULL,
            project TEXT NOT NULL,
            title TEXT NOT NULL,
            mtime REAL NOT NULL,
            size INTEGER NOT NULL
        )
        """
    )
    con.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
            path UNINDEXED,
            source UNINDEXED,
            doc_id UNINDEXED,
            project,
            title,
            body,
            tokenize='trigram'
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_meta_doc_id ON files_meta(doc_id)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_meta_source ON files_meta(source)")
    return con


def _canonicalize_repo_name(candidate: str) -> str:
    c_low = candidate.lower()
    for r in _known_repos():
        if r.lower() == c_low:
            return r
    return candidate


def _infer_project_from_path(p_str: str) -> str:
    s = (p_str or "").strip()
    if not s:
        return ""
    if "homelab-scripts" in s:
        return "homelab"
    m = re.search(r"/Volumes/Other/[Cc]ode/([^/\"'\s\\]+)", s)
    if m:
        seg = m.group(1).strip()
        if seg and not seg.startswith(".") and not seg.startswith("macos-audit-"):
            known_map = {r.lower(): r for r in _known_repos()}
            if seg.lower() in known_map:
                return known_map[seg.lower()]
            if "." not in seg:
                return seg
    m2 = re.search(r"-+Volumes-Other-[Cc]ode-([^/\"'\s\\]+)", s)
    if m2:
        slug = m2.group(1).strip("-")
        slug_low = slug.lower()
        for r in _known_repos():
            rl = r.lower()
            if slug_low == rl or slug_low.startswith(rl + "-"):
                return r
        if slug and slug_low not in RESERVED_NON_REPO_TAGS and not slug_low.startswith("macos-audit"):
            return slug.split("-")[0]
    return ""


def _infer_project_from_cwd(cwd_str: str) -> str:
    s = (cwd_str or "").strip().rstrip("/")
    if not s:
        return ""
    inferred = _infer_project_from_path(s)
    if inferred:
        return inferred
    p = Path(s)
    if p in (CODE_ROOT, HOME) or p.name.lower() in ("code", "other", "catserver", "users", "volumes", "tmp"):
        return ""
    return p.name


def _infer_dominant_repo_from_lines(lines: Iterable[str]) -> str:
    known_map = {r.lower(): r for r in _known_repos()}
    counts: Counter[str] = Counter()
    for line in lines:
        if "/Volumes/Other/" not in line and "homelab-scripts" not in line:
            continue
        for m in RE_CODE_REPO.finditer(line):
            seg = m.group(1)
            if seg.startswith(".") or seg.startswith("macos-audit-"):
                continue
            canon = known_map.get(seg.lower())
            if canon:
                counts[canon] += 1
            elif "." not in seg and seg.lower() not in RESERVED_NON_REPO_TAGS:
                counts[seg] += 1
        if "homelab-scripts" in line:
            counts["homelab"] += 1
    return counts.most_common(1)[0][0] if counts else ""


def _read_bounded_lines(path: Path, head_bytes: int = 320_000, tail_bytes: int = 480_000) -> list[str]:
    try:
        sz = path.stat().st_size
        with open(path, "rb") as f:
            if sz <= head_bytes + tail_bytes:
                raw = f.read()
            else:
                h = f.read(head_bytes)
                f.seek(max(head_bytes, sz - tail_bytes))
                t = f.read()
                t_nl = t.find(b"\n")
                if t_nl >= 0:
                    t = t[t_nl + 1 :]
                raw = h + b"\n" + t
        return raw.decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []


def _extract_session_uuid(path: Path) -> str:
    in_name = RE_UUID_TAIL.findall(path.name)
    if in_name:
        return in_name[-1].lower()
    in_path = RE_UUID_TAIL.findall(str(path))
    if in_path:
        return in_path[-1].lower()
    return path.stem


def _xml_attr_cross(val: str) -> str:
    s = (val or "").replace("\r\n", " ").replace("\n", " ").strip()
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def _escape_like(val: str) -> str:
    return val.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _extract_markdown_doc(path: Path, source: str) -> tuple[str, str, str, str]:
    try:
        raw_bytes = path.read_bytes()
    except OSError:
        return path.stem, "", path.name, ""
    head_preview = raw_bytes[:24_576].decode("utf-8", errors="replace")
    if len(raw_bytes) <= 262_144:
        raw = raw_bytes.decode("utf-8", errors="replace")
    else:
        # Keep 64KB head (preserves frontmatter/H1/overview) + 192KB newest tail without UTF-8 or single-newline loss.
        head_b = raw_bytes[:65_536]
        h_nl = head_b.rfind(b"\n")
        if h_nl >= 32_768:
            head_b = head_b[:h_nl]
        tail_b = raw_bytes[-196_608:]
        t_nl = tail_b.find(b"\n")
        if 0 <= t_nl < len(tail_b) - 1:
            tail_b = tail_b[t_nl + 1 :]
        else:
            while tail_b and (tail_b[0] & 0xC0) == 0x80:
                tail_b = tail_b[1:]
        raw = (
            head_b.decode("utf-8", errors="ignore")
            + "\n... [middle truncated] ...\n"
            + tail_b.decode("utf-8", errors="replace")
        )

    proj = _infer_project_from_path(str(path))
    fm_title = ""
    body_lines = head_preview.splitlines()
    if body_lines and body_lines[0].strip() == "---":
        end_fm = -1
        for idx in range(1, min(len(body_lines), 60)):
            if body_lines[idx].strip() in ("---", "..."):
                end_fm = idx
                break
        if end_fm > 0:
            for fl in body_lines[1:end_fm]:
                m_fm = re.match(r"^(?:title|name)\s*:\s*(.+)$", fl.strip(), re.I)
                if m_fm:
                    val = m_fm.group(1).strip().strip("\"'").strip()
                    if val and (not fm_title or fl.strip().lower().startswith("title:")):
                        fm_title = val
            body_lines = body_lines[end_fm + 1 :]

    h1_title = ""
    h2_title = ""
    in_fence = False
    for line in body_lines[:80]:
        s = line.strip()
        if s.startswith("```") or s.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence or not s.startswith("#"):
            continue
        m_h = re.match(r"^(#{1,6})\s+(.+)$", s)
        if not m_h:
            continue
        lvl, h_txt = len(m_h.group(1)), m_h.group(2).strip()
        if lvl == 1 and not h1_title:
            h1_title = h_txt
            break
        if lvl == 2 and not h2_title:
            h2_title = h_txt

    if path.name == "SKILL.md" and fm_title:
        title = (
            f"{fm_title} — {h1_title}"
            if (h1_title and fm_title.lower() not in h1_title.lower())
            else (h1_title or fm_title)
        )[:100]
    else:
        title = (h1_title or fm_title or h2_title or path.name)[:100]

    if source == "memo":
        if path.parent == SHARED_PROJECTS_DIR:
            proj = path.stem
            doc_id = f"projects/{path.stem}"
        else:
            proj = "global"
            doc_id = path.stem
    elif source == "adr":
        try:
            rel = path.relative_to(CODE_ROOT)
            doc_id = str(rel)
            if not proj and rel.parts:
                proj = rel.parts[0]
        except ValueError:
            doc_id = f"{path.parent.name}/{path.name}"
    elif source == "memory":
        doc_id = f"codex/{path.stem}"
    elif source == "vault":
        proj = "vault"
        try:
            doc_id = str(path.relative_to(OBSIDIAN_VAULT_DIR)).removesuffix(".md")
        except ValueError:
            doc_id = path.stem
    else:
        doc_id = path.stem
    return doc_id, proj, title, raw


def _trim_chunks_head_tail(chunks: list[str], budget: int) -> str:
    if budget <= 0:
        return "\n".join(chunks)
    total = sum(len(c) + 1 for c in chunks)
    if total <= budget:
        return "\n".join(chunks)
    half = budget // 2
    head: list[str] = []
    h_used = 0
    for c in chunks:
        if h_used + len(c) > half and head:
            break
        head.append(c)
        h_used += len(c) + 1
    tail: list[str] = []
    t_used = 0
    for c in reversed(chunks[len(head) :]):
        if t_used + len(c) > half and tail:
            break
        tail.append(c)
        t_used += len(c) + 1
    tail.reverse()
    omitted = max(0, len(chunks) - len(head) - len(tail))
    mid_note = [f"... [omitted {omitted} middle messages] ..."] if omitted else []
    return "\n".join(head + mid_note + tail)


def _extract_agy_doc(path: Path, *, full_scan: bool = False, budget: int = 140_000) -> tuple[str, str, str, str]:
    # path: ~/.gemini/{antigravity,antigravity-cli}/brain/<cid>/.system_generated/logs/transcript.jsonl
    cid = path.parts[-4]
    if full_scan:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
    else:
        lines = _read_bounded_lines(path, head_bytes=300_000, tail_bytes=500_000)
    msg_cap = 0 if (full_scan and budget <= 0) else (32_000 if full_scan else 4_000)
    sum_cap = 0 if (full_scan and budget <= 0) else (48_000 if full_scan else 8_000)
    proj = ""
    title = ""
    chunks: list[str] = []
    used = 0
    for line in lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        stype = obj.get("type", "")
        content = str(obj.get("content") or "")
        if not proj and "Active Workspaces:" in content:
            m = re.search(r"Active Workspaces:\s*\n-\s*([^\n]+)", content)
            if m:
                proj = _infer_project_from_cwd(m.group(1))
        if stype == "USER_INPUT":
            m = RE_USER_REQ.search(content)
            txt = (m.group(1) if m else content).strip()
            if txt and not title:
                title = txt.splitlines()[0][:90]
            if txt:
                seg = f"[USER] {txt[:msg_cap] if msg_cap > 0 else txt}"
                chunks.append(seg)
                used += len(seg)
        elif stype == "CHECKPOINT":
            seg = f"[SUMMARY] {content[:sum_cap] if sum_cap > 0 else content}"
            chunks.append(seg)
            used += len(seg)
        elif stype == "PLANNER_RESPONSE":
            vis = content.strip()
            if vis:
                seg = f"[ASSISTANT] {vis[:msg_cap] if msg_cap > 0 else vis}"
                chunks.append(seg)
                used += len(seg)
            for tc in (obj.get("tool_calls") or [])[:6]:
                tname = tc.get("name", "")
                if tname in ("update_focus", "update_steps"):
                    continue
                args = tc.get("args") or {}
                cmd = args.get("CommandLine") or args.get("Path") or args.get("cwd") or ""
                if not cmd and tname in ("mcp_agy-fast_fast_apply_edits", "apply_edits"):
                    epaths = [str(e.get("path")) for e in (args.get("edits") or []) if isinstance(e, dict) and e.get("path")]
                    cmd = " ".join(epaths)
                elif not cmd and tname in ("mcp_agy-fast_fast_batch_search", "batch_search"):
                    qpats = [str(q.get("pattern")) for q in (args.get("queries") or []) if isinstance(q, dict) and q.get("pattern")]
                    cmd = " | ".join(qpats)
                if cmd:
                    flat_cmd = " ".join(str(cmd).splitlines())[:300]
                    seg = f"[TOOL:{tname}] {flat_cmd}"
                    chunks.append(seg)
                    used += len(seg)
        if not full_scan and budget > 0 and used >= budget:
            break
    if not proj:
        proj = _infer_dominant_repo_from_lines(lines)
    return cid, proj, (title or f"AGY {cid[:8]}"), _trim_chunks_head_tail(chunks, budget)


def _extract_text_from_msg_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                itype = item.get("type", "")
                if itype in ("thinking", "reasoning", "redacted_thinking"):
                    continue
                txt = item.get("text") or item.get("input_text") or item.get("output_text") or ""
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
        return "\n".join(parts)
    return ""


def _extract_codex_doc(path: Path, *, full_scan: bool = False, budget: int = 120_000) -> tuple[str, str, str, str]:
    cid = _extract_session_uuid(path)
    if full_scan:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
    else:
        lines = _read_bounded_lines(path, head_bytes=260_000, tail_bytes=420_000)
    msg_cap = 0 if (full_scan and budget <= 0) else (32_000 if full_scan else 4_000)
    proj = ""
    title = ""
    chunks: list[str] = []
    used = 0
    for line in lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        otype = obj.get("type", "")
        payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj
        if not proj:
            cwd = payload.get("cwd") or obj.get("cwd") or ""
            if cwd:
                proj = _infer_project_from_cwd(str(cwd))
        if otype == "event_msg" and isinstance(payload, dict):
            ev_type = payload.get("type", "")
            if ev_type in ("task_complete", "turn_aborted", "error"):
                err = payload.get("error")
                err_msg = err.get("message") if isinstance(err, dict) else (str(err) if err else "")
                if err_msg:
                    seg = f"[ERROR] ({ev_type}) {err_msg[:2000]}"
                    chunks.append(seg)
                    used += len(seg)
                elif ev_type == "turn_aborted":
                    reason = payload.get("reason") or "aborted"
                    seg = f"[EVENT] (turn_aborted) {str(reason)[:500]}"
                    chunks.append(seg)
                    used += len(seg)
                continue
        role = payload.get("role") or ("user" if otype == "user_message" else ("assistant" if otype == "agent_message" else ""))
        if role == "developer":
            continue
        txt = payload.get("message") if isinstance(payload.get("message"), str) else _extract_text_from_msg_content(payload.get("content"))
        if not txt and isinstance(obj.get("text"), str):
            txt = obj["text"]
        if isinstance(txt, str) and txt.strip():
            s = txt.strip()
            if role == "user" and not title and not s.startswith("<environment_context") and not s.startswith("# AGENTS.md"):
                title = s.splitlines()[0][:90]
            if not s.startswith("<environment_context"):
                tag = (role or "NOTE").upper()
                seg = f"[{tag}] {s[:msg_cap] if msg_cap > 0 else s}"
                chunks.append(seg)
                used += len(seg)
        if not full_scan and budget > 0 and used >= budget:
            break
    if not proj:
        proj = _infer_dominant_repo_from_lines(lines)
    return cid, proj, (title or f"Codex {cid[:8]}"), _trim_chunks_head_tail(chunks, budget)


def _extract_pi_or_claude_doc(path: Path, source: str, *, full_scan: bool = False, budget: int = 110_000) -> tuple[str, str, str, str]:
    cid = _extract_session_uuid(path)
    if full_scan:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
    else:
        lines = _read_bounded_lines(path, head_bytes=220_000, tail_bytes=360_000)
    msg_cap = 0 if (full_scan and budget <= 0) else (24_000 if full_scan else 3_500)
    proj = _infer_project_from_path(str(path))
    title = ""
    chunks: list[str] = []
    used = 0
    for line in lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not proj and obj.get("cwd"):
            proj = _infer_project_from_cwd(str(obj["cwd"]))
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
        role = msg.get("role") or obj.get("type") or ""
        if role not in ("user", "assistant", "human"):
            continue
        txt = _extract_text_from_msg_content(msg.get("content"))
        if txt:
            s = txt.strip()
            if role in ("user", "human") and not title:
                title = s.splitlines()[0][:90]
            seg = f"[{role.upper()}] {s[:msg_cap] if msg_cap > 0 else s}"
            chunks.append(seg)
            used += len(seg)
        if not full_scan and budget > 0 and used >= budget:
            break
    if not proj:
        proj = _infer_dominant_repo_from_lines(lines)
    return cid, proj, (title or f"{source} {cid[:8]}"), _trim_chunks_head_tail(chunks, budget)


def _discover_sources() -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []

    # Tier 0: Unified Shared Memories (PROFILE.md, MEMO.md, projects/*.md)
    for p in (SHARED_PROFILE_PATH, SHARED_MEMO_PATH):
        if p.is_file():
            found.append((p, "memo"))
    if SHARED_PROJECTS_DIR.is_dir():
        for fp in sorted(SHARED_PROJECTS_DIR.glob("*.md")):
            if fp.is_file() and not fp.name.startswith("."):
                found.append((fp, "memo"))

    # Tier 1: Project ADRs, AGENTS.md, README.md & Repo-Scoped Skills
    if CODE_ROOT.is_dir():
        for entry in sorted(CODE_ROOT.iterdir()):
            if not entry.is_dir() or entry.name.startswith(".") or entry.name.startswith("macos-audit-"):
                continue
            for top_doc in ("AGENTS.md", "CLAUDE.md", "GEMINI.md", "README.md"):
                td = entry / top_doc
                if td.is_file():
                    found.append((td, "adr"))
            skills_dir = entry / ".agents" / "skills"
            if skills_dir.is_dir():
                for sk in sorted(skills_dir.glob("*/SKILL.md")):
                    if sk.is_file():
                        found.append((sk, "adr"))
            docs_dir = entry / "docs"
            if docs_dir.is_dir():
                for root, dirs, files in os.walk(docs_dir):
                    dirs[:] = [d for d in dirs if d not in SKIP_CODE_DIRS]
                    for fn in files:
                        if fn.endswith(".md"):
                            fp = Path(root) / fn
                            if fp.is_file():
                                found.append((fp, "adr"))

    # Tier 2: Active Codex Distilled Memories
    for cp in (
        HOME / ".codex" / "memories" / "memory_summary.md",
        HOME / ".codex" / "memories" / "MEMORY.md",
    ):
        if cp.is_file():
            found.append((cp, "memory"))

    # Tier 3a: Codex Rollout Summaries & iCloud Obsidian Vault
    for p_str in sorted(glob.glob(str(HOME / ".codex" / "memories" / "rollout_summaries" / "*.md"))):
        found.append((Path(p_str), "rollout"))
    if OBSIDIAN_VAULT_DIR.is_dir():
        for root, dirs, files in os.walk(OBSIDIAN_VAULT_DIR):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for fn in files:
                if fn.endswith(".md") and not fn.startswith("."):
                    found.append((Path(root) / fn, "vault"))

    # 3. Antigravity sessions
    for app in ("antigravity", "antigravity-cli"):
        brain = HOME / ".gemini" / app / "brain"
        found.extend((p, "agy") for p in brain.glob("*/.system_generated/logs/transcript.jsonl"))

    # 4. Codex sessions
    for sub in ("sessions", "archived_sessions"):
        c_root = HOME / ".codex" / sub
        if c_root.is_dir():
            for root, _, files in os.walk(c_root):
                for fn in files:
                    if fn.endswith(".jsonl"):
                        found.append((Path(root) / fn, "codex"))

    # 5. Pi sessions
    pi_root = HOME / ".pi" / "agent" / "sessions"
    if pi_root.is_dir():
        for root, _, files in os.walk(pi_root):
            for fn in files:
                if fn.endswith(".jsonl"):
                    found.append((Path(root) / fn, "pi"))

    # 6. Claude sessions (skip internal workflow subagent journals that collide with parent session UUID)
    cl_root = HOME / ".claude" / "projects"
    if cl_root.is_dir():
        for root, _, files in os.walk(cl_root):
            root_parts = Path(root).parts
            if "subagents" in root_parts and "workflows" in root_parts:
                continue
            for fn in files:
                if fn.endswith(".jsonl") and fn != "journal.jsonl":
                    found.append((Path(root) / fn, "claude"))

    return found


def _latest_shared_mem_mtime() -> float:
    latest = 0.0
    for p in (SHARED_PROFILE_PATH, SHARED_MEMO_PATH):
        try:
            if p.is_file():
                latest = max(latest, p.stat().st_mtime)
        except OSError:
            pass
    if SHARED_PROJECTS_DIR.is_dir():
        try:
            for fp in SHARED_PROJECTS_DIR.glob("*.md"):
                if fp.is_file() and not fp.name.startswith("."):
                    latest = max(latest, fp.stat().st_mtime)
        except OSError:
            pass
    return latest


def _sync_tier0_memos() -> dict[str, Any]:
    """Fast incremental sync of Tier 0 shared-memory/*.md without traversing full disk sessions."""
    global _KNOWN_REPOS_CACHE
    _KNOWN_REPOS_CACHE = None
    t0 = time.perf_counter()
    tier0_files: list[Path] = []
    for p in (SHARED_PROFILE_PATH, SHARED_MEMO_PATH):
        if p.is_file():
            tier0_files.append(p)
    if SHARED_PROJECTS_DIR.is_dir():
        for fp in sorted(SHARED_PROJECTS_DIR.glob("*.md")):
            if fp.is_file() and not fp.name.startswith("."):
                tier0_files.append(fp)

    existing: dict[str, tuple[float, int]] = {}
    if DB_PATH.exists():
        rcon = _connect_db(readonly=True)
        try:
            existing = {
                row[0]: (row[1], row[2])
                for row in rcon.execute("SELECT path, mtime, size FROM files_meta WHERE source = 'memo'").fetchall()
            }
        except sqlite3.Error:
            existing = {}
        finally:
            rcon.close()

    seen_paths: set[str] = set()
    skipped = 0
    to_upsert: list[tuple[str, str, str, str, str, float, int, str, bool]] = []
    for path in tier0_files:
        p_str = str(path)
        seen_paths.add(p_str)
        try:
            st = path.stat()
        except OSError:
            continue
        prev = existing.get(p_str)
        if prev is not None and prev[0] == st.st_mtime and prev[1] == st.st_size:
            skipped += 1
            continue
        doc_id, proj, title, body = _extract_markdown_doc(path, "memo")
        to_upsert.append((p_str, "memo", doc_id, proj, title, st.st_mtime, st.st_size, body, prev is not None))

    stale = set(existing.keys()) - seen_paths
    con = _connect_db()
    try:
        if to_upsert or stale:
            con.execute("BEGIN IMMEDIATE")
            with con:
                for p_str, source, doc_id, proj, title, mtime, sz, body, had_prev in to_upsert:
                    if had_prev:
                        con.execute("DELETE FROM docs_fts WHERE path = ?", (p_str,))
                    con.execute(
                        "INSERT OR REPLACE INTO files_meta(path, source, doc_id, project, title, mtime, size) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (p_str, source, doc_id, proj, title, mtime, sz),
                    )
                    if body.strip():
                        con.execute(
                            "INSERT INTO docs_fts(path, source, doc_id, project, title, body) VALUES (?, ?, ?, ?, ?, ?)",
                            (p_str, source, doc_id, proj, title, body),
                        )
                for sp in stale:
                    con.execute("DELETE FROM files_meta WHERE path = ?", (sp,))
                    con.execute("DELETE FROM docs_fts WHERE path = ?", (sp,))
        counts = dict(con.execute("SELECT source, count(*) FROM files_meta GROUP BY source").fetchall())
    finally:
        con.close()

    if (to_upsert or stale) and STAMP_PATH.exists():
        try:
            if (time.time() - STAMP_PATH.stat().st_mtime) < SYNC_TTL_SEC:
                STAMP_PATH.touch()
        except OSError:
            pass

    return {
        "db_path": str(DB_PATH),
        "updated": len(to_upsert),
        "skipped": skipped,
        "removed": len(stale),
        "counts": counts,
        "total_docs": sum(counts.values()),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def sync_index(rebuild: bool = False, quiet: bool = True, force: bool = False) -> dict[str, Any]:
    global _KNOWN_REPOS_CACHE
    _KNOWN_REPOS_CACHE = None
    t0 = time.perf_counter()
    if not rebuild and not force and quiet and DB_PATH.exists() and STAMP_PATH.exists():
        try:
            stamp_mtime = STAMP_PATH.stat().st_mtime
            if (time.time() - stamp_mtime) < SYNC_TTL_SEC and _latest_shared_mem_mtime() <= stamp_mtime:
                con = _connect_db(readonly=True)
                try:
                    counts = dict(con.execute("SELECT source, count(*) FROM files_meta GROUP BY source").fetchall())
                finally:
                    con.close()
                return {
                    "db_path": str(DB_PATH),
                    "updated": 0,
                    "skipped": sum(counts.values()),
                    "removed": 0,
                    "counts": counts,
                    "total_docs": sum(counts.values()),
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "cached_ttl": True,
                }
        except OSError:
            pass

    # Phase 1: Snapshot existing metadata & extract modified documents OUTSIDE write lock.
    existing: dict[str, tuple[float, int]] = {}
    if not rebuild and DB_PATH.exists():
        rcon = _connect_db(readonly=True)
        try:
            existing = {
                row[0]: (row[1], row[2])
                for row in rcon.execute("SELECT path, mtime, size FROM files_meta").fetchall()
            }
        except sqlite3.Error:
            existing = {}
        finally:
            rcon.close()

    candidates = _discover_sources()
    seen_paths: set[str] = set()
    skipped = 0
    to_upsert: list[tuple[str, str, str, str, str, float, int, str, bool]] = []

    for path, source in candidates:
        p_str = str(path)
        seen_paths.add(p_str)
        try:
            st = path.stat()
        except OSError:
            continue
        prev = existing.get(p_str)
        if prev is not None and prev[0] == st.st_mtime and prev[1] == st.st_size:
            skipped += 1
            continue

        if source in ("memo", "memory", "adr", "rollout", "vault"):
            doc_id, proj, title, body = _extract_markdown_doc(path, source)
        elif source == "agy":
            doc_id, proj, title, body = _extract_agy_doc(path)
        elif source == "codex":
            doc_id, proj, title, body = _extract_codex_doc(path)
        else:
            doc_id, proj, title, body = _extract_pi_or_claude_doc(path, source)
        to_upsert.append((p_str, source, doc_id, proj, title, st.st_mtime, st.st_size, body, prev is not None))

    stale = (set() if rebuild else (set(existing.keys()) - seen_paths))

    # Phase 2: Short atomic SQLite transaction (in-memory tuples only, zero disk/iCloud traversal under lock).
    con = _connect_db()
    try:
        if rebuild or to_upsert or stale:
            con.execute("BEGIN IMMEDIATE")
            with con:
                if rebuild:
                    con.execute("DELETE FROM docs_fts")
                    con.execute("DELETE FROM files_meta")
                for p_str, source, doc_id, proj, title, mtime, sz, body, had_prev in to_upsert:
                    if had_prev and not rebuild:
                        con.execute("DELETE FROM docs_fts WHERE path = ?", (p_str,))
                    con.execute(
                        "INSERT OR REPLACE INTO files_meta(path, source, doc_id, project, title, mtime, size) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (p_str, source, doc_id, proj, title, mtime, sz),
                    )
                    if body.strip():
                        con.execute(
                            "INSERT INTO docs_fts(path, source, doc_id, project, title, body) VALUES (?, ?, ?, ?, ?, ?)",
                            (p_str, source, doc_id, proj, title, body),
                        )
                for sp in stale:
                    con.execute("DELETE FROM files_meta WHERE path = ?", (sp,))
                    con.execute("DELETE FROM docs_fts WHERE path = ?", (sp,))
        counts = dict(con.execute("SELECT source, count(*) FROM files_meta GROUP BY source").fetchall())
    finally:
        con.close()

    try:
        STAMP_PATH.touch()
    except OSError:
        pass
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    stats = {
        "db_path": str(DB_PATH),
        "updated": len(to_upsert),
        "skipped": skipped,
        "removed": len(stale),
        "counts": counts,
        "total_docs": sum(counts.values()),
        "elapsed_ms": round(elapsed_ms, 1),
    }
    if not quiet:
        print(json.dumps(stats, ensure_ascii=False, indent=2))
    return stats


def _extract_snippet(body: str, pattern: re.Pattern[str], ctx: int = 120, max_hits: int = 2) -> list[str]:
    snippets: list[str] = []
    for m in pattern.finditer(body):
        s = max(0, m.start() - ctx)
        e = min(len(body), m.end() + ctx)
        snip = body[s:e].replace("\n", " ").strip()
        if s > 0:
            snip = "…" + snip
        if e < len(body):
            snip = snip + "…"
        snippets.append(snip)
        if len(snippets) >= max_hits:
            break
    return snippets


def _tokenize_search_query(q_clean: str) -> list[str]:
    tokens = [m[0] or m[1] for m in re.findall(r'"([^"]+)"|(\S+)', q_clean)]
    return [t.strip() for t in tokens if t.strip()]


def search_cross(
    query: str,
    *,
    source: str = "all",
    project: str = "",
    regex: bool = False,
    case_sensitive: bool = False,
    context_chars: int = 120,
    max_per_doc: int = 2,
    limit: int = 25,
    as_json: bool = False,
) -> int:
    t0 = time.perf_counter()
    q_clean = query.strip()
    if not q_clean:
        print("Empty search query", file=sys.stderr)
        return 2

    srcs: list[str] = []
    if source and source != "all":
        raw_srcs = [s.strip() for s in source.split(",") if s.strip()]
        invalid = [s for s in raw_srcs if s not in VALID_CROSS_SOURCES]
        if invalid:
            print(
                f"Invalid --source '{','.join(invalid)}'. Valid sources: {', '.join(sorted(VALID_CROSS_SOURCES))}, agy-deep",
                file=sys.stderr,
            )
            return 2
        srcs = list(dict.fromkeys(raw_srcs))

    flags = 0 if case_sensitive else re.IGNORECASE
    where_clauses: list[str] = []
    params: list[Any] = []

    if regex:
        try:
            pat = re.compile(query, flags)
        except re.error as exc:
            print(f"Invalid regex '{query}': {exc}", file=sys.stderr)
            return 2
        token_pats = [pat]
    else:
        tokens = _tokenize_search_query(q_clean) or [q_clean]
        token_pats = [re.compile(re.escape(t), flags) for t in tokens]
        pat = re.compile("|".join(re.escape(t) for t in sorted(set(tokens), key=len, reverse=True)), flags)
        fts_terms = ['"' + t.replace('"', '""') + '"' for t in tokens if len(t) >= 3]
        short_terms = [t for t in tokens if len(t) < 3]
        if fts_terms:
            where_clauses.append("docs_fts MATCH ?")
            params.append("{title body} : " + " AND ".join(fts_terms))
        for st_tok in short_terms:
            esc_like = _escape_like(st_tok)
            where_clauses.append("(docs_fts.body LIKE ? ESCAPE '\\' OR docs_fts.title LIKE ? ESCAPE '\\')")
            like_q = f"%{esc_like}%"
            params.extend([like_q, like_q])

    if srcs and "all" not in srcs:
        placeholders = ",".join("?" for _ in srcs)
        where_clauses.append(f"docs_fts.source IN ({placeholders})")
        params.extend(srcs)

    if srcs == ["memo"]:
        sync_stats = _sync_tier0_memos()
    else:
        sync_stats = sync_index(rebuild=False, quiet=True)

    if project and project not in ("current", "outside"):
        ep = _escape_like(project.strip())
        where_clauses.append(
            "(docs_fts.project LIKE ? ESCAPE '\\' OR docs_fts.path LIKE ? ESCAPE '\\' "
            "OR (docs_fts.source IN ('memo', 'memory') AND docs_fts.body LIKE ? ESCAPE '\\'))"
        )
        params.extend([f"%{ep}%", f"%{ep}%", f"%project={ep}%"])

    con = _connect_db(readonly=True)
    try:
        where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
        sql = f"""
            SELECT docs_fts.path, docs_fts.source, docs_fts.doc_id, docs_fts.project,
                   docs_fts.title, docs_fts.body, files_meta.mtime
            FROM docs_fts
            JOIN files_meta ON files_meta.path = docs_fts.path
            {where_sql}
        """
        # 4-tier authority order: Tier 0 (memo) -> Tier 1 (adr) -> Tier 2 (codex memory) -> Tier 3 (rollout/vault/sessions)
        sql += " ORDER BY CASE docs_fts.source WHEN 'memo' THEN 0 WHEN 'adr' THEN 1 WHEN 'memory' THEN 2 ELSE 3 END, files_meta.mtime DESC, docs_fts.rowid"
        hits: list[dict[str, Any]] = []
        total_hits = 0
        for path_s, src, doc_id, proj, title, body, mtime in con.execute(sql, params):
            combined = f"{title}\n{body}"
            if not all(tp.search(combined) for tp in token_pats):
                continue
            if limit > 0 and len(hits) >= limit:
                total_hits += 1
                continue
            snips = _extract_snippet(combined, pat, ctx=context_chars, max_hits=max(1, max_per_doc))
            if not snips:
                continue
            total_hits += 1
            hits.append(
                {
                    "source": src,
                    "doc_id": doc_id,
                    "short_id": doc_id[:12] if len(doc_id) > 16 and "/" not in doc_id else doc_id,
                    "project": proj,
                    "title": title,
                    "path": path_s,
                    "mtime": mtime,
                    "updated": dt.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M"),
                    "snippets": snips,
                }
            )
    finally:
        con.close()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if as_json:
        print(
            json.dumps(
                {
                    "query": query,
                    "source": source,
                    "total_matched_docs": total_hits,
                    "elapsed_ms": round(elapsed_ms, 1),
                    "index_total_docs": sync_stats["total_docs"],
                    "results": hits,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(
        f"xmem search '{query}' (source={source}, matched={total_hits}/{sync_stats['total_docs']} docs, {elapsed_ms:.1f}ms):"
    )
    if not hits:
        print("  (no matches across indexed memories, ADRs, or sessions)")
        return 0

    for idx, h in enumerate(hits, 1):
        proj_tag = f" [{h['project']}]" if h["project"] else ""
        ref = f"{h['source']}:{h['doc_id'][:8]}" if h["source"] in ("agy", "codex", "pi", "claude") else f"{h['source']}:{h['doc_id']}"
        print(f"{idx:>2d}. [{ref}]{proj_tag} ({h['updated']}) {h['title']}")
        if h["source"] in ("memo", "memory", "adr", "rollout", "vault"):
            print(f"    file: {h['path']}")
        for sn in h["snippets"]:
            print(f"    > {sn}")
    return 0


def _query_cross_meta(
    src_filter: str,
    key: str,
    *,
    id_only: bool = False,
    project: str = "",
    exact_only: bool = False,
) -> list[tuple[Any, ...]]:
    con = _connect_db(readonly=True)
    esc = _escape_like(key)
    proj_clause = ""
    proj_params: list[str] = []
    if project and project not in ("current", "outside"):
        ep = _escape_like(project.strip())
        proj_clause = " AND (project LIKE ? ESCAPE '\\' OR path LIKE ? ESCAPE '\\')"
        proj_params = [f"%{ep}%", f"%{ep}%"]
    rank_order = "CASE source WHEN 'memo' THEN 0 WHEN 'adr' THEN 1 WHEN 'memory' THEN 2 ELSE 3 END, mtime DESC"
    src_clause = ""
    src_params: list[str] = []
    if src_filter:
        src_clause = "source = ? AND "
        src_params = [src_filter]
    try:
        # 1. Canonical exact doc_id / namespace alias match (Tier 0 -> Tier 3 precedence)
        exact = con.execute(
            f"""
            SELECT path, source, doc_id, project, title, mtime, size
            FROM files_meta
            WHERE {src_clause}(
                LOWER(doc_id) IN (
                    LOWER(?),
                    LOWER('projects/' || ?),
                    LOWER('codex/' || ?)
                )
                OR LOWER(doc_id) LIKE LOWER('%/.agents/skills/' || ? || '/skill.md') ESCAPE '\\'
            ){proj_clause}
            ORDER BY {rank_order}
            LIMIT 5
            """,
            [*src_params, key, key, key, esc, *proj_params],
        ).fetchall()
        if exact:
            return [exact[0]]
        if exact_only:
            return []

        # 2. Escaped prefix / path match
        if id_only:
            return con.execute(
                f"SELECT path, source, doc_id, project, title, mtime, size FROM files_meta WHERE {src_clause}doc_id LIKE ? ESCAPE '\\'{proj_clause} ORDER BY {rank_order} LIMIT 10",
                [*src_params, f"{esc}%", *proj_params],
            ).fetchall()
        if src_filter:
            return con.execute(
                f"SELECT path, source, doc_id, project, title, mtime, size FROM files_meta WHERE {src_clause}(doc_id LIKE ? ESCAPE '\\' OR path LIKE ? ESCAPE '\\'){proj_clause} ORDER BY {rank_order} LIMIT 10",
                [*src_params, f"%{esc}%", f"%{esc}%", *proj_params],
            ).fetchall()
        return con.execute(
            f"SELECT path, source, doc_id, project, title, mtime, size FROM files_meta WHERE (doc_id LIKE ? ESCAPE '\\' OR path LIKE ? ESCAPE '\\'){proj_clause} ORDER BY {rank_order} LIMIT 10",
            [f"{esc}%", f"%{esc}%", *proj_params],
        ).fetchall()
    finally:
        con.close()


RE_FENCE_OPEN = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$")
RE_H2_LINE = re.compile(r"^#{2}[ \t]+(.+?)[ \t]*$")
RE_H3_LINE = re.compile(r"^#{3}[ \t]+(.+?)[ \t]*$")
RE_TABLE_SEP = re.compile(r"^\|?[\s:|-]+\|[\s:|-]*$")
RE_HR_LINE = re.compile(r"^(?:-\s*){3,}$|^(?:\*\s*){3,}$|^(?:_\s*){3,}$")


def _strip_md_inline_decorations(line: str) -> str:
    s = line.strip()
    s = re.sub(r"^(?:>[ \t]*)+", "", s)
    s = re.sub(r"^#{1,6}[ \t]+", "", s)
    s = re.sub(r"^\[!(?:NOTE|TIP|IMPORTANT|WARNING|CAUTION)\][ \t]*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"^(?:[-*+][ \t]+|\d+[.)][ \t]+)", "", s)
    s = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = s.replace("**", "").replace("__", "").replace("~~", "").replace("`", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _extract_section_summary(body_lines: list[tuple[str, str]], max_len: int = 110) -> str:
    """Pick first meaningful non-empty body line (preferring non-code lines), strip Markdown, cap at max_len."""
    code_fallback = ""
    for raw_line, kind in body_lines:
        if kind == "fence":
            continue
        s = raw_line.strip()
        if not s:
            continue
        if kind == "code":
            if not code_fallback and not s.startswith("#!"):
                code_fallback = re.sub(r"\s+", " ", s).strip()
            continue
        if s.startswith("<!--") and s.endswith("-->"):
            continue
        if RE_HR_LINE.match(s) or RE_TABLE_SEP.match(s):
            continue
        cleaned = _strip_md_inline_decorations(s)
        if not cleaned:
            continue
        if len(cleaned) > max_len:
            return cleaned[: max_len - 1].rstrip() + "…"
        return cleaned
    if code_fallback:
        if len(code_fallback) > max_len:
            return code_fallback[: max_len - 1].rstrip() + "…"
        return code_fallback
    return ""


def parse_md_sections(txt: str, *, allow_h3_fallback: bool = True) -> tuple[list[dict[str, Any]], int]:
    """Parse Markdown into ## sections (or ### fallback when no ## exists), ignoring fenced code blocks."""
    lines = txt.splitlines()
    start_idx = 0
    if lines and lines[0].strip() == "---":
        for idx in range(1, min(len(lines), 60)):
            if lines[idx].strip() in ("---", "..."):
                start_idx = idx + 1
                break

    line_kinds: list[str] = ["normal"] * len(lines)
    h2_hits: list[tuple[int, str]] = []
    h3_hits: list[tuple[int, str]] = []

    in_fence = False
    fence_char = ""
    fence_len = 0

    for idx in range(start_idx, len(lines)):
        line = lines[idx]
        if not in_fence:
            fm = RE_FENCE_OPEN.match(line)
            if fm:
                marker, rest = fm.group(1), fm.group(2)
                if marker[0] == "~" or "`" not in rest:
                    in_fence = True
                    fence_char = marker[0]
                    fence_len = len(marker)
                    line_kinds[idx] = "fence"
                    continue
        else:
            if re.match(rf"^[ \t]{{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", line):
                in_fence = False
                line_kinds[idx] = "fence"
            else:
                line_kinds[idx] = "code"
            continue

        m2 = RE_H2_LINE.match(line)
        if m2:
            h2_hits.append((idx, m2.group(1).strip()))
            continue
        m3 = RE_H3_LINE.match(line)
        if m3:
            h3_hits.append((idx, m3.group(1).strip()))

    if h2_hits:
        chosen, level = h2_hits, 2
    elif allow_h3_fallback and h3_hits:
        chosen, level = h3_hits, 3
    else:
        return [], 0

    sections: list[dict[str, Any]] = []
    for pos, (l_start, heading) in enumerate(chosen):
        l_end = chosen[pos + 1][0] if (pos + 1 < len(chosen)) else len(lines)
        raw_sec = "\n".join(lines[l_start:l_end]).rstrip()
        body_pairs = [(lines[j], line_kinds[j]) for j in range(l_start + 1, l_end)]
        chars = len(raw_sec)
        sections.append(
            {
                "index": pos + 1,
                "level": level,
                "heading": heading,
                "raw_text": raw_sec,
                "chars": chars,
                "est_tokens": estimate_tokens(chars),
                "summary": _extract_section_summary(body_pairs, max_len=110),
            }
        )
    return sections, level


def has_exact_cross_doc(target: str, *, project: str = "") -> bool:
    """Return True if target canonically matches an exact Tier 0-2 Markdown document."""
    key = target.strip()
    if not key:
        return False
    src_filter = ""
    if ":" in key:
        pfx, rest = key.split(":", 1)
        if pfx in VALID_CROSS_SOURCES and pfx != "all":
            src_filter = pfx
            key = rest.strip()
    if not key:
        return False
    _sync_tier0_memos()
    rows = _query_cross_meta(src_filter, key, project=project, exact_only=True)
    if rows:
        return rows[0][1] in MARKDOWN_CROSS_SOURCES
    if src_filter == "memo":
        return False
    sync_index(rebuild=False, quiet=True)
    rows = _query_cross_meta(src_filter, key, project=project, exact_only=True)
    return bool(rows and rows[0][1] in MARKDOWN_CROSS_SOURCES)


def resolve_cross_doc(
    target: str,
    *,
    max_chars: int = 40_000,
    no_tools: bool = False,
    id_only: bool = False,
    project: str = "",
    exact_only: bool = False,
    toc: bool = False,
    section: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Resolve and extract an indexed session or memory/ADR document."""
    src_filter = ""
    key = target.strip()
    if ":" in key:
        pfx, rest = key.split(":", 1)
        if pfx in ("agy", "codex", "pi", "claude", "memo", "memory", "adr", "rollout", "vault"):
            src_filter = pfx
            key = rest.strip()
    if not key:
        return None

    rows: list[tuple[Any, ...]] = []
    if src_filter == "memo":
        _sync_tier0_memos()
        rows = _query_cross_meta(src_filter, key, id_only=id_only, project=project, exact_only=exact_only)
    else:
        if not src_filter and exact_only:
            _sync_tier0_memos()
            rows = _query_cross_meta("", key, id_only=id_only, project=project, exact_only=True)
            if rows and rows[0][1] != "memo":
                rows = []
        if not rows:
            sync_stats = sync_index(rebuild=False, quiet=True)
            rows = _query_cross_meta(src_filter, key, id_only=id_only, project=project, exact_only=exact_only)
            if not rows and sync_stats.get("cached_ttl"):
                sync_index(rebuild=False, quiet=True, force=True)
                rows = _query_cross_meta(src_filter, key, id_only=id_only, project=project, exact_only=exact_only)

    if not rows:
        return None

    distinct_docs = []
    seen_ids: set[tuple[str, str]] = set()
    for r in rows:
        sig = (str(r[1]), str(r[2]))
        if sig not in seen_ids:
            seen_ids.add(sig)
            distinct_docs.append(r)
    if len(distinct_docs) > 1:
        cands = ", ".join(f"{r[1]}:{str(r[2])[:16]}" for r in distinct_docs[:5])
        raise ValueError(f"Ambiguous cross-agent target '{target}' matches {len(distinct_docs)} docs: {cands}")

    path_s, src, doc_id, proj, title, _mtime, raw_size = distinct_docs[0]
    p = Path(path_s)
    if not p.exists():
        return None

    if (toc or section is not None) and src not in MARKDOWN_CROSS_SOURCES:
        raise NonMarkdownTargetError(
            f"--toc / --section only applies to Markdown documents (memo, adr, memory, vault, rollout), not {src} session '{doc_id}'."
        )

    actual_bytes = int(p.stat().st_size) if p.is_file() else int(raw_size or 0)
    scan_budget = 0 if max_chars <= 0 else max(240_000, max_chars * 2)
    if src in MARKDOWN_CROSS_SOURCES:
        text = p.read_text(encoding="utf-8", errors="replace")
    elif src == "agy":
        _, _, _, text = _extract_agy_doc(p, full_scan=True, budget=scan_budget)
    elif src == "codex":
        _, _, _, text = _extract_codex_doc(p, full_scan=True, budget=scan_budget)
    else:
        _, _, _, text = _extract_pi_or_claude_doc(p, src, full_scan=True, budget=scan_budget)

    ref = f"{src}:{doc_id}"
    if toc:
        sections, heading_lvl = parse_md_sections(text, allow_h3_fallback=True)
        budget_info = _check_shared_mem_budget(p, actual_bytes)
        lvl_note = f" (H{heading_lvl})" if heading_lvl else ""
        budget_suffix = f" {budget_info[1]}" if budget_info else ""
        total_chars = len(text)
        total_tok = estimate_tokens(total_chars)
        lines_out = [
            f"TOC [{ref}] {title}",
            f"Path: {path_s}",
            f"Size: {actual_bytes:,d} bytes ({actual_bytes / 1024.0:.1f} KB), {total_chars:,d} chars (~{total_tok:,d} tok) | Sections: {len(sections)}{lvl_note}{budget_suffix}",
            "",
        ]
        if sections:
            for s in sections:
                sum_part = f" — {s['summary']}" if s["summary"] else ""
                lines_out.append(
                    f"  [#{s['index']}] {s['heading']} ({s['chars']:,d} chars, ~{s['est_tokens']:,d} tok){sum_part}"
                )
            lines_out.append("")
            lines_out.append(f'Tip: xmem read "{ref}#1" or xmem read "{ref}#<keyword>"')
        else:
            lines_out.append(f'  (no ## or ### sections found; run \'xmem read "{ref}"\' to read full document)')
        toc_text = "\n".join(lines_out) + "\n"
        return {
            "mode": "toc",
            "source": src,
            "id": doc_id,
            "ref": ref,
            "project": proj,
            "title": title,
            "path": path_s,
            "raw_bytes": actual_bytes,
            "total_chars": total_chars,
            "total_est_tokens": total_tok,
            "heading_level": heading_lvl,
            "section_count": len(sections),
            "budget_bytes": budget_info[0] if budget_info else None,
            "over_budget": bool(budget_info),
            "budget_warning": budget_info[1] if budget_info else None,
            "sections": [
                {k: s[k] for k in ("index", "level", "heading", "chars", "est_tokens", "summary")}
                for s in sections
            ],
            "output_chars": len(toc_text),
            "content": toc_text,
            "xml": toc_text,
            "md": toc_text,
        }

    if section is not None:
        sel = section.strip()
        sections, _heading_lvl = parse_md_sections(text, allow_h3_fallback=True)
        if not sections:
            raise SectionSelectionError(
                f"Document '{ref}' has no ## or ### sections to select from."
            )
        if re.fullmatch(r"[+-]?\d+", sel):
            idx = int(sel)
            if idx < 1 or idx > len(sections):
                preview = "\n".join(f"  [#{s['index']}] {s['heading']}" for s in sections[:15])
                more = (
                    f"\n  ... ({len(sections) - 15} more; run 'xmem read \"{ref}\" --toc')"
                    if len(sections) > 15
                    else ""
                )
                raise SectionSelectionError(
                    f"Section index {idx} out of range for '{ref}' (valid range: 1..{len(sections)}).\nAvailable sections:\n{preview}{more}"
                )
            matched = [sections[idx - 1]]
        else:
            kw_low = sel.lower()
            matched = [s for s in sections if kw_low in s["heading"].lower()]
            if not matched:
                preview = "\n".join(f"  [#{s['index']}] {s['heading']}" for s in sections[:25])
                more = (
                    f"\n  ... ({len(sections) - 25} more; run 'xmem read \"{ref}\" --toc')"
                    if len(sections) > 25
                    else ""
                )
                raise SectionSelectionError(
                    f"No section heading matching '{sel}' in '{ref}' (0/{len(sections)} sections matched).\nAvailable sections:\n{preview}{more}"
                )

        idx_tag = ",".join(f"#{s['index']}" for s in matched)
        match_banner = f"matched {len(matched)}/{len(sections)} sections ({idx_tag})"
        sec_body = "\n\n".join(s["raw_text"] for s in matched)
        if no_tools:
            sec_body = "\n".join(l for l in sec_body.splitlines() if not l.startswith("[TOOL:"))
        if max_chars > 0 and len(sec_body) > max_chars:
            half = max_chars // 2
            sec_body = (
                sec_body[:half]
                + f"\n\n... [truncated {len(sec_body) - max_chars} middle chars in selected sections; pass --full for lossless reading] ...\n\n"
                + sec_body[-half:]
            )
        safe_xml_body = re.sub(r"</(xmem_doc\s*)>", r"<\/\1>", sec_body, flags=re.IGNORECASE)
        header = (
            f'<xmem_doc source="{_xml_attr_cross(src)}" id="{_xml_attr_cross(doc_id)}" '
            f'project="{_xml_attr_cross(proj)}" path="{_xml_attr_cross(path_s)}" '
            f'section="{_xml_attr_cross(sel)}" matched="{len(matched)}/{len(sections)}" sections="{idx_tag}">\n'
            f"<!-- {match_banner} -->\n"
        )
        footer = "\n</xmem_doc>\n"
        md_header = (
            f"# [{ref}] {title} ({match_banner})\n"
            f"- project: `{proj or '-'}`\n"
            f"- path: `{path_s}`\n"
            f"- selector: `{sel}`\n\n"
        )
        return {
            "mode": "section",
            "source": src,
            "id": doc_id,
            "ref": ref,
            "project": proj,
            "title": title,
            "path": path_s,
            "raw_bytes": actual_bytes,
            "section_selector": sel,
            "matched_sections": len(matched),
            "total_sections": len(sections),
            "matched_indices": [s["index"] for s in matched],
            "output_chars": len(sec_body),
            "content": sec_body,
            "xml": header + safe_xml_body + footer,
            "md": md_header + sec_body + "\n",
        }

    if no_tools:
        text = "\n".join(l for l in text.splitlines() if not l.startswith("[TOOL:"))
    if max_chars > 0 and len(text) > max_chars:
        trunc_chars = len(text) - max_chars
        half = max_chars // 2
        if src in MARKDOWN_CROSS_SOURCES:
            secs, _ = parse_md_sections(text, allow_h3_fallback=True)
            if secs:
                trunc_note = (
                    f"\n\n... [truncated {trunc_chars} middle chars across {len(secs)} sections; "
                    f"run 'xmem read {ref} --toc' or 'xmem read \"{ref}#<1..{len(secs)}|keyword>\"' "
                    f"for lossless section reading] ...\n\n"
                )
            else:
                trunc_note = f"\n\n... [truncated {trunc_chars} middle chars; pass --full for lossless reading] ...\n\n"
        else:
            trunc_note = f"\n\n... [truncated {trunc_chars} middle chars] ...\n\n"
        text = text[:half] + trunc_note + text[-half:]

    safe_xml_body = re.sub(r"</(xmem_doc\s*)>", r"<\/\1>", text, flags=re.IGNORECASE)
    header = (
        f'<xmem_doc source="{_xml_attr_cross(src)}" id="{_xml_attr_cross(doc_id)}" '
        f'project="{_xml_attr_cross(proj)}" path="{_xml_attr_cross(path_s)}">\n'
    )
    footer = "\n</xmem_doc>\n"
    md_header = f"# [{src}:{doc_id}] {title}\n- project: `{proj or '-'}`\n- path: `{path_s}`\n\n"
    return {
        "source": src,
        "id": doc_id,
        "project": proj,
        "title": title,
        "path": path_s,
        "raw_bytes": actual_bytes,
        "output_chars": len(text),
        "content": text,
        "xml": header + safe_xml_body + footer,
        "md": md_header + text + "\n",
    }


RE_SECRET_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
RE_SECRET_TOKEN_PREFIX = re.compile(
    r"(?:"
    r"sk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|AIza[0-9A-Za-z\-_]{30,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|xox[baprs]-[0-9A-Za-z-]{10,}"
    r"|glpat-[A-Za-z0-9_-]{20,}"
    r"|cfut_[A-Za-z0-9_-]{20,}"
    r")"
)
RE_SECRET_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{16,}\b")
RE_SECRET_URL_CRED = re.compile(r"https?://[^/\s:@\"'`]+:([^/\s:@\"'`]{6,})@")
RE_SECRET_BARK_URL = re.compile(r"https://api\.day\.app/([A-Za-z0-9]{18,})(?=[/?#\s\"'`)\]>,;]|$)")
RE_SECRET_ASSIGNMENT = re.compile(
    r"(?:(?:api[_-]?key|secret[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"auth[_-]?token|client[_-]?secret|password|passwd)|(?<![A-Za-z0-9])bearer)\b"
    r"[ \t]*(?:[:=][ \t]*|[ \t]+)"
    r'(?:"([A-Za-z0-9_\-./+=$<>~{}]{16,})"'
    r"|'([A-Za-z0-9_\-./+=$<>~{}]{16,})'"
    r"|`([A-Za-z0-9_\-./+=$<>~{}]{16,})`"
    r"|([A-Za-z0-9_\-./+=$<>~{}]{16,}))",
    re.IGNORECASE,
)

_SECRET_PLACEHOLDER_SUBSTRS = (
    "redacted",
    "your_",
    "your-",
    "example",
    "placeholder",
    "xxxx",
    "changeme",
    "dummy",
)


def _is_placeholder_token(val: str) -> bool:
    low = val.lower()
    if any(p in low for p in _SECRET_PLACEHOLDER_SUBSTRS):
        return True
    if re.search(r"[xX*]{4,}", val):
        return True
    return False


def _is_safe_assigned_value(val: str) -> bool:
    if any(ch in val for ch in ("$", "<", ">", "{", "}")):
        return True
    if "_" in val and re.fullmatch(r"[A-Z][A-Z0-9_]+", val):
        return True
    if _is_placeholder_token(val):
        return True
    if val.startswith(("/", "./", "../", "~/")) or val.lower().startswith("path/to/"):
        return True
    if "/" in val and re.search(
        r"\.(?:md|txt|json|ya?ml|toml|ini|cfg|conf|env|pem|key|crt|pub|sh|py|rs|ts|js|sql|db|sqlite|log|sock|lock)$",
        val,
        re.IGNORECASE,
    ):
        return True
    if re.fullmatch(r"[a-z]+(?:[_-][a-z]+)+", val):
        return True
    return False


def _detect_secret(text: str) -> Optional[str]:
    """Detect high-confidence raw credentials/secrets; return rule category or None."""
    if RE_SECRET_PRIVATE_KEY.search(text):
        return "private-key"
    for m in RE_SECRET_TOKEN_PREFIX.finditer(text):
        if not _is_placeholder_token(m.group(0)):
            return "api-token-prefix"
    if RE_SECRET_JWT.search(text):
        return "jwt"
    for m in RE_SECRET_URL_CRED.finditer(text):
        pwd = m.group(1)
        if not any(ch in pwd for ch in ("$", "<", ">", "{", "}")) and not _is_placeholder_token(pwd):
            return "url-embedded-secret"
    for m in RE_SECRET_BARK_URL.finditer(text):
        if not _is_placeholder_token(m.group(1)):
            return "url-embedded-secret"
    for m in RE_SECRET_ASSIGNMENT.finditer(text):
        val = m.group(1) or m.group(2) or m.group(3) or m.group(4) or ""
        if val and not _is_safe_assigned_value(val):
            return "secret-assignment"
    return None


def _resolve_memo_target(project: str) -> tuple[Path, str, str]:
    p_raw = (project or "").strip()
    if p_raw:
        if (
            "/" in p_raw
            or "\\" in p_raw
            or p_raw.startswith(".")
            or ".." in p_raw
            or any(c in p_raw for c in ("\0", "\n", "\r", ":"))
        ):
            raise ValueError(
                f"Invalid project name '{project}': must be a bare repository or tag name without path separators or leading dots."
            )
    p_low = p_raw.lower()
    if p_raw and p_low not in RESERVED_NON_REPO_TAGS:
        canon = _canonicalize_repo_name(p_raw)
        repo_dir = CODE_ROOT / canon
        proj_file = SHARED_PROJECTS_DIR / f"{canon}.md"
        if repo_dir.is_dir() or proj_file.is_file():
            return proj_file, canon, f"# {canon} 项目跨端记忆档案\n\n"
    if p_low in ("", "global", "system", "code", "other"):
        norm_proj = "global"
    elif p_low in ("homelab", "homelab-scripts"):
        norm_proj = "homelab"
    else:
        norm_proj = p_raw
    return SHARED_MEMO_PATH, norm_proj, "# 跨端共享确定性记忆库 (MEMO)\n\n"


def cmd_memo_add(
    title: str,
    body: str,
    *,
    project: str = "",
    tag: str = "ops",
    allow_secret: bool = False,
) -> int:
    if not title.strip() or not body.strip():
        print("Error: memo title and body must not be empty.", file=sys.stderr)
        return 2
    if not allow_secret:
        secret_rule = _detect_secret(f"{title}\n{body}")
        if secret_rule is not None:
            print(
                f"Error: Refusing to write memo — detected potential raw credential/secret (category: {secret_rule}). "
                f"Redact secrets to placeholders (e.g. <REDACTED> or $ENV_VAR) before saving, or pass --allow-secret if intentional.",
                file=sys.stderr,
            )
            return 2

    target_path, norm_proj, default_header = _resolve_memo_target(project)
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    proj_part = f" | project={norm_proj}" if (target_path == SHARED_MEMO_PATH and norm_proj) else ""
    entry_block = f"## [{now}] [{tag}]{proj_part} {title.strip()}\n\n{body.strip()}\n"

    target_path.parent.mkdir(parents=True, exist_ok=True)
    orig_mode: Optional[int] = None
    if target_path.exists():
        existing_text = target_path.read_text(encoding="utf-8")
        try:
            orig_mode = target_path.stat().st_mode & 0o777
        except OSError:
            orig_mode = None
    else:
        existing_text = default_header

    base = (existing_text.rstrip("\n") + "\n\n") if existing_text.strip() else ""
    new_content = base + entry_block

    tmp_path = target_path.parent / f".{target_path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(new_content)
            f.flush()
            os.fsync(f.fileno())
        if orig_mode is not None:
            try:
                os.chmod(tmp_path, orig_mode)
            except OSError:
                pass
        os.replace(tmp_path, target_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    _sync_tier0_memos()
    print(f"Recorded memo into {target_path} and updated FTS5 index.")

    try:
        st_size = target_path.stat().st_size
    except OSError:
        st_size = len(new_content.encode("utf-8"))
    budget_info = _check_shared_mem_budget(target_path, st_size)
    if budget_info is not None:
        print(
            f"Warning: {target_path} ({st_size / 1024.0:.1f} KB) {budget_info[1]}",
            file=sys.stderr,
        )
    return 0


def _split_md_h2_sections(txt: str) -> list[tuple[str, str]]:
    secs, _ = parse_md_sections(txt, allow_h3_fallback=False)
    out: list[tuple[str, str]] = []
    for s in secs:
        body_lines = s["raw_text"].splitlines()[1:]
        flat = " ".join(l.strip() for l in body_lines if l.strip())
        out.append((s["heading"], flat))
    return out


def cmd_memo_list(limit: int = 20, *, project: str = "") -> int:
    files = [p for p in (SHARED_PROFILE_PATH, SHARED_MEMO_PATH) if p.is_file()]
    if SHARED_PROJECTS_DIR.is_dir():
        files.extend(sorted(p for p in SHARED_PROJECTS_DIR.glob("*.md") if not p.name.startswith(".")))
    if not files:
        print("(no shared memos recorded yet)")
        return 0

    p_filter = (project or "").strip()
    if p_filter:
        p_low = p_filter.lower()
        matched_entries: list[tuple[str, str, str]] = []
        for fp in files:
            rel = str(fp.relative_to(SHARED_MEM_DIR))
            file_matches = (fp.parent == SHARED_PROJECTS_DIR and p_low in fp.stem.lower()) or (
                p_low in ("profile", "global") and fp in (SHARED_PROFILE_PATH, SHARED_MEMO_PATH)
            )
            for heading, summary in _split_md_h2_sections(fp.read_text(encoding="utf-8", errors="replace")):
                if file_matches or f"project={p_low}" in heading.lower() or p_low in heading.lower():
                    matched_entries.append((rel, heading, summary[:150]))
        shown = matched_entries[-limit:] if limit > 0 else matched_entries
        print(f"Shared Memos matching project='{p_filter}' ({len(shown)}/{len(matched_entries)} sections):")
        for rel, heading, summary in shown:
            print(f"  * [{rel}] {heading}")
            if summary:
                print(f"    {summary}")
        return 0

    print(f"Shared Memory Store ({SHARED_MEM_DIR}, {len(files)} files):")
    dated_entries: list[tuple[str, str, str, str]] = []
    memo_fallbacks: list[tuple[str, str, str]] = []
    for fp in files:
        rel = str(fp.relative_to(SHARED_MEM_DIR))
        st_size = fp.stat().st_size
        sz_kb = st_size / 1024.0
        secs = _split_md_h2_sections(fp.read_text(encoding="utf-8", errors="replace"))
        budget_info = _check_shared_mem_budget(fp, st_size)
        budget_tag = f" {budget_info[1]}" if budget_info else ""
        print(f"  - {rel:28s} ({sz_kb:5.1f} KB, {len(secs):2d} sections){budget_tag}")
        for heading, summary in secs:
            m_ts = re.match(r"^\[(\d{4}-\d{2}-\d{2}[^\]]*)\]", heading)
            if m_ts:
                dated_entries.append((m_ts.group(1), rel, heading, summary[:150]))
            elif fp == SHARED_MEMO_PATH:
                memo_fallbacks.append((rel, heading, summary[:150]))

    if dated_entries:
        dated_entries.sort(key=lambda x: x[0], reverse=True)
        shown_d = dated_entries[:limit] if limit > 0 else dated_entries
        print(f"\nRecent Timestamped Memos ({len(shown_d)}/{len(dated_entries)} across shared-memory):")
        for _ts, rel, heading, summary in shown_d:
            print(f"  * [{rel}] {heading}")
            if summary:
                print(f"    {summary}")
    elif memo_fallbacks:
        shown_f = memo_fallbacks[:limit] if limit > 0 else memo_fallbacks
        print(f"\nGlobal Memo Sections ({len(shown_f)}/{len(memo_fallbacks)} from MEMO.md):")
        for _rel, heading, summary in shown_f:
            print(f"  * {heading}")
            if summary:
                print(f"    {summary}")
    return 0
