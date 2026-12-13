#!/usr/bin/env python3
"""Cross-agent SQLite FTS5 (trigram) memory, ADR & session index/reader for xmem.

Zero third-party dependencies (pure Python 3 stdlib + built-in SQLite 3.34+ FTS5).
Indexes and reads across:
  1. memory : ~/.config/magpie/shared-memory/MEMO.md, Codex memories, Pi hermes-memory
  2. adr    : /Volumes/Other/Code/*/{AGENTS.md,CLAUDE.md,GEMINI.md,docs/**/*.md}
  3. agy    : ~/.gemini/{antigravity,antigravity-cli}/brain/*/transcript.jsonl
  4. codex  : ~/.codex/{sessions,archived_sessions}/**/*.jsonl
  5. pi     : ~/.pi/agent/sessions/**/*.jsonl
  6. claude : ~/.claude/projects/**/*.jsonl
"""

from __future__ import annotations

import datetime as dt
import glob
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Optional

HOME = Path.home()
CODE_ROOT = Path("/Volumes/Other/Code")
CACHE_DIR = HOME / ".cache" / "xmem"
DB_PATH = CACHE_DIR / "fts.sqlite"
STAMP_PATH = CACHE_DIR / ".last_sync"
SYNC_TTL_SEC = 20.0
SHARED_MEMO_PATH = HOME / ".config" / "magpie" / "shared-memory" / "MEMO.md"

RE_USER_REQ = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
RE_UUID_TAIL = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)
SKIP_CODE_DIRS = {".git", "node_modules", "target", ".next", "dist", "build", "third_party", "__pycache__", ".venv"}


def _connect_db() -> sqlite3.Connection:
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


def _infer_project_from_path(p_str: str) -> str:
    m = re.search(r"/Volumes/Other/[Cc]ode/([^/]+)", p_str)
    if m:
        return m.group(1)
    m2 = re.search(r"--Volumes-Other-[Cc]ode-([^-/\s]+)", p_str)
    if m2:
        return m2.group(1)
    return ""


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
        raw = path.read_bytes()[:262_144].decode("utf-8", errors="replace")
    except OSError:
        return path.stem, "", path.name, ""
    proj = _infer_project_from_path(str(path))
    if not proj and "projects-memory" in str(path):
        parts = path.parts
        if "projects-memory" in parts:
            idx = parts.index("projects-memory")
            if idx + 1 < len(parts):
                proj = parts[idx + 1]
    title = path.name
    for line in raw.splitlines()[:25]:
        s = line.strip()
        if s.startswith("#"):
            title = s.lstrip("#").strip()[:100] or path.name
            break
    if source == "adr":
        try:
            doc_id = str(path.relative_to(CODE_ROOT))
        except ValueError:
            doc_id = f"{path.parent.name}/{path.name}"
    else:
        doc_id = f"{proj}/{path.stem}" if (proj and "projects-memory" in str(path)) else path.stem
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
                proj = _infer_project_from_path(m.group(1)) or Path(m.group(1).strip()).name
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
                cmd = args.get("CommandLine") or args.get("Path") or ""
                if cmd:
                    flat_cmd = " ".join(str(cmd).splitlines())[:300]
                    seg = f"[TOOL:{tname}] {flat_cmd}"
                    chunks.append(seg)
                    used += len(seg)
        if not full_scan and budget > 0 and used >= budget:
            break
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
                proj = _infer_project_from_path(str(cwd)) or Path(str(cwd)).name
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
            proj = _infer_project_from_path(str(obj["cwd"])) or Path(str(obj["cwd"])).name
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
    return cid, proj, (title or f"{source} {cid[:8]}"), _trim_chunks_head_tail(chunks, budget)


def _discover_sources() -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []

    # 1. Distilled Memories
    mem_candidates = [
        SHARED_MEMO_PATH,
        HOME / ".codex" / "memories" / "MEMORY.md",
        HOME / ".pi" / "agent" / "pi-hermes-memory" / "MEMORY.md",
        HOME / ".pi" / "agent" / "pi-hermes-memory" / "failures.md",
        HOME / ".pi" / "agent" / "pi-hermes-memory" / "USER.md",
    ]
    for p in mem_candidates:
        if p.is_file():
            found.append((p, "memory"))
    for p_str in glob.glob(str(HOME / ".codex" / "memories" / "rollout_summaries" / "*.md")):
        found.append((Path(p_str), "memory"))
    pm_root = HOME / ".pi" / "agent" / "projects-memory"
    if pm_root.is_dir():
        for root, _, files in os.walk(pm_root):
            for fn in files:
                if fn.endswith(".md") and not fn.startswith("."):
                    found.append((Path(root) / fn, "memory"))
    pi_hskills = HOME / ".pi" / "agent" / "pi-hermes-memory" / "skills"
    if pi_hskills.is_dir():
        for root, _, files in os.walk(pi_hskills):
            for fn in files:
                if fn.endswith(".md") and not fn.startswith("."):
                    found.append((Path(root) / fn, "memory"))

    # 2. Project ADRs & AGENTS.md
    if CODE_ROOT.is_dir():
        for entry in sorted(CODE_ROOT.iterdir()):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            for top_doc in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
                td = entry / top_doc
                if td.is_file():
                    found.append((td, "adr"))
            docs_dir = entry / "docs"
            if docs_dir.is_dir():
                for root, dirs, files in os.walk(docs_dir):
                    dirs[:] = [d for d in dirs if d not in SKIP_CODE_DIRS]
                    for fn in files:
                        if fn.endswith(".md"):
                            fp = Path(root) / fn
                            try:
                                if fp.stat().st_size <= 262_144:
                                    found.append((fp, "adr"))
                            except OSError:
                                pass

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

    # 6. Claude sessions
    cl_root = HOME / ".claude" / "projects"
    if cl_root.is_dir():
        for root, _, files in os.walk(cl_root):
            for fn in files:
                if fn.endswith(".jsonl"):
                    found.append((Path(root) / fn, "claude"))

    return found


def sync_index(rebuild: bool = False, quiet: bool = True, force: bool = False) -> dict[str, Any]:
    t0 = time.perf_counter()
    if not rebuild and not force and quiet and DB_PATH.exists() and STAMP_PATH.exists():
        try:
            if (time.time() - STAMP_PATH.stat().st_mtime) < SYNC_TTL_SEC:
                con = _connect_db()
                counts = dict(con.execute("SELECT source, count(*) FROM files_meta GROUP BY source").fetchall())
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
    con = _connect_db()
    # Serialize the metadata snapshot with updates, including an atomic rebuild.
    con.execute("BEGIN IMMEDIATE")
    if rebuild:
        con.execute("DELETE FROM docs_fts")
        con.execute("DELETE FROM files_meta")
    existing: dict[str, tuple[float, int]] = {
        row[0]: (row[1], row[2])
        for row in con.execute("SELECT path, mtime, size FROM files_meta").fetchall()
    }

    candidates = _discover_sources()
    seen_paths: set[str] = set()
    updated = 0
    skipped = 0

    with con:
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

            if source in ("memory", "adr"):
                doc_id, proj, title, body = _extract_markdown_doc(path, source)
            elif source == "agy":
                doc_id, proj, title, body = _extract_agy_doc(path)
            elif source == "codex":
                doc_id, proj, title, body = _extract_codex_doc(path)
            else:
                doc_id, proj, title, body = _extract_pi_or_claude_doc(path, source)

            if prev is not None:
                con.execute("DELETE FROM docs_fts WHERE path = ?", (p_str,))
            con.execute(
                "INSERT OR REPLACE INTO files_meta(path, source, doc_id, project, title, mtime, size) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (p_str, source, doc_id, proj, title, st.st_mtime, st.st_size),
            )
            if body.strip():
                con.execute(
                    "INSERT INTO docs_fts(path, source, doc_id, project, title, body) VALUES (?, ?, ?, ?, ?, ?)",
                    (p_str, source, doc_id, proj, title, body),
                )
            updated += 1

        stale = set(existing.keys()) - seen_paths
        for sp in stale:
            con.execute("DELETE FROM files_meta WHERE path = ?", (sp,))
            con.execute("DELETE FROM docs_fts WHERE path = ?", (sp,))

    counts = dict(con.execute("SELECT source, count(*) FROM files_meta GROUP BY source").fetchall())
    con.close()
    try:
        STAMP_PATH.touch()
    except OSError:
        pass
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    stats = {
        "db_path": str(DB_PATH),
        "updated": updated,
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
    sync_stats = sync_index(rebuild=False, quiet=True)
    con = _connect_db()

    flags = 0 if case_sensitive else re.IGNORECASE
    pat_str = query if regex else re.escape(query)
    try:
        pat = re.compile(pat_str, flags)
    except re.error as exc:
        print(f"Invalid regex '{query}': {exc}", file=sys.stderr)
        return 2

    where_clauses: list[str] = []
    params: list[Any] = []

    if not query.strip():
        print("Empty search query", file=sys.stderr)
        con.close()
        return 2
    if not regex and len(query) >= 3:
        escaped_q = '"' + query.replace('"', '""') + '"'
        where_clauses.append("docs_fts MATCH ?")
        params.append("{title body} : " + escaped_q)
    elif not regex and query.strip():
        where_clauses.append("(docs_fts.body LIKE ? OR docs_fts.title LIKE ?)")
        like_q = f"%{query.strip()}%"
        params.extend([like_q, like_q])

    if source and source != "all":
        srcs = [s.strip() for s in source.split(",") if s.strip()]
        placeholders = ",".join("?" for _ in srcs)
        where_clauses.append(f"docs_fts.source IN ({placeholders})")
        params.extend(srcs)

    if project and project not in ("current", "outside"):
        where_clauses.append("(docs_fts.project LIKE ? OR docs_fts.path LIKE ?)")
        params.extend([f"%{project}%", f"%{project}%"])

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    sql = f"""
        SELECT docs_fts.path, docs_fts.source, docs_fts.doc_id, docs_fts.project,
               docs_fts.title, docs_fts.body, files_meta.mtime
        FROM docs_fts
        JOIN files_meta ON files_meta.path = docs_fts.path
        {where_sql}
    """
    # Rank before constructing snippets. Count every match even with a display limit.
    sql += " ORDER BY CASE docs_fts.source WHEN 'memory' THEN 0 WHEN 'adr' THEN 1 ELSE 2 END, files_meta.mtime DESC, docs_fts.rowid"
    hits: list[dict[str, Any]] = []
    total_hits = 0
    for path_s, src, doc_id, proj, title, body, mtime in con.execute(sql, params):
        combined = f"{title}\n{body}"
        if limit > 0 and len(hits) >= limit:
            total_hits += bool(pat.search(combined))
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
        if h["source"] in ("memory", "adr"):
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
) -> list[tuple[Any, ...]]:
    con = _connect_db()
    esc = _escape_like(key)
    proj_clause = ""
    proj_params: list[str] = []
    if project and project not in ("current", "outside"):
        ep = _escape_like(project)
        proj_clause = " AND (project LIKE ? ESCAPE '\\' OR path LIKE ? ESCAPE '\\')"
        proj_params = [f"%{ep}%", f"%{ep}%"]
    try:
        # 1. Exact doc_id match always wins
        if src_filter:
            exact = con.execute(
                f"SELECT path, source, doc_id, project, title, mtime, size FROM files_meta WHERE source = ? AND LOWER(doc_id) = LOWER(?){proj_clause} ORDER BY mtime DESC LIMIT 5",
                [src_filter, key, *proj_params],
            ).fetchall()
        else:
            exact = con.execute(
                f"SELECT path, source, doc_id, project, title, mtime, size FROM files_meta WHERE LOWER(doc_id) = LOWER(?){proj_clause} ORDER BY mtime DESC LIMIT 5",
                [key, *proj_params],
            ).fetchall()
        if exact:
            return [exact[0]]

        # 2. Escaped prefix / path match
        if src_filter:
            if id_only:
                return con.execute(
                    f"SELECT path, source, doc_id, project, title, mtime, size FROM files_meta WHERE source = ? AND doc_id LIKE ? ESCAPE '\\'{proj_clause} ORDER BY mtime DESC LIMIT 10",
                    [src_filter, f"{esc}%", *proj_params],
                ).fetchall()
            return con.execute(
                f"SELECT path, source, doc_id, project, title, mtime, size FROM files_meta WHERE source = ? AND (doc_id LIKE ? ESCAPE '\\' OR path LIKE ? ESCAPE '\\'){proj_clause} ORDER BY mtime DESC LIMIT 10",
                [src_filter, f"%{esc}%", f"%{esc}%", *proj_params],
            ).fetchall()
        if id_only:
            return con.execute(
                f"SELECT path, source, doc_id, project, title, mtime, size FROM files_meta WHERE doc_id LIKE ? ESCAPE '\\'{proj_clause} ORDER BY mtime DESC LIMIT 10",
                [f"{esc}%", *proj_params],
            ).fetchall()
        return con.execute(
            f"SELECT path, source, doc_id, project, title, mtime, size FROM files_meta WHERE (doc_id LIKE ? ESCAPE '\\' OR path LIKE ? ESCAPE '\\'){proj_clause} ORDER BY mtime DESC LIMIT 10",
            [f"{esc}%", f"%{esc}%", *proj_params],
        ).fetchall()
    finally:
        con.close()


def resolve_cross_doc(
    target: str,
    *,
    max_chars: int = 40_000,
    no_tools: bool = False,
    id_only: bool = False,
    project: str = "",
) -> Optional[dict[str, Any]]:
    """Resolve and extract an indexed session or memory/ADR document."""
    sync_stats = sync_index(rebuild=False, quiet=True)
    src_filter = ""
    key = target.strip()
    if ":" in key:
        pfx, rest = key.split(":", 1)
        if pfx in ("agy", "codex", "pi", "claude", "memory", "adr"):
            src_filter = pfx
            key = rest.strip()
    if not key:
        return None

    rows = _query_cross_meta(src_filter, key, id_only=id_only, project=project)
    if not rows and sync_stats.get("cached_ttl"):
        sync_index(rebuild=False, quiet=True, force=True)
        rows = _query_cross_meta(src_filter, key, id_only=id_only, project=project)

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

    scan_budget = 0 if max_chars <= 0 else max(240_000, max_chars * 2)
    if src in ("memory", "adr"):
        text = p.read_text(encoding="utf-8", errors="replace")
    elif src == "agy":
        _, _, _, text = _extract_agy_doc(p, full_scan=True, budget=scan_budget)
    elif src == "codex":
        _, _, _, text = _extract_codex_doc(p, full_scan=True, budget=scan_budget)
    else:
        _, _, _, text = _extract_pi_or_claude_doc(p, src, full_scan=True, budget=scan_budget)

    if no_tools:
        text = "\n".join(l for l in text.splitlines() if not l.startswith("[TOOL:"))
    if max_chars > 0 and len(text) > max_chars:
        half = max_chars // 2
        text = text[:half] + f"\n\n... [truncated {len(text) - max_chars} middle chars] ...\n\n" + text[-half:]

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
        "raw_bytes": int(raw_size or 0),
        "output_chars": len(text),
        "content": text,
        "xml": header + safe_xml_body + footer,
        "md": md_header + text + "\n",
    }


def read_cross(target: str, *, max_chars: int = 40_000, no_tools: bool = False, as_json: bool = False) -> Optional[int]:
    """Read indexed session or memory/ADR document by `<source>:<id>` or bare UUID prefix.
    Returns exit code if matched, or None if not found in cross sources.
    """
    doc = resolve_cross_doc(target, max_chars=max_chars, no_tools=no_tools)
    if doc is None:
        return None

    if as_json:
        print(
            json.dumps(
                {k: doc[k] for k in ("source", "id", "project", "title", "path", "output_chars", "content")},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    sys.stdout.write(doc["xml"])
    return 0


def cmd_memo_add(title: str, body: str, *, project: str = "", tag: str = "ops") -> int:
    SHARED_MEMO_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not SHARED_MEMO_PATH.exists():
        SHARED_MEMO_PATH.write_text("# 跨端共享确定性记忆库 (xmem)\n\n", encoding="utf-8")
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    proj_part = f" | project={project}" if project else ""
    entry = f"\n## [{now}] [{tag}]{proj_part} {title.strip()}\n\n{body.strip()}\n"
    with open(SHARED_MEMO_PATH, "a", encoding="utf-8") as f:
        f.write(entry)
    sync_index(rebuild=False, quiet=True, force=True)
    print(f"Recorded memo into {SHARED_MEMO_PATH} and updated FTS5 index.")
    return 0


def cmd_memo_list(limit: int = 20) -> int:
    if not SHARED_MEMO_PATH.exists():
        print("(no shared memos recorded yet)")
        return 0
    txt = SHARED_MEMO_PATH.read_text(encoding="utf-8", errors="replace")
    blocks = [b.strip() for b in re.split(r"(?m)^## ", txt) if b.strip() and not b.startswith("# ")]
    print(f"Shared Memos ({min(limit, len(blocks))}/{len(blocks)} from {SHARED_MEMO_PATH}):")
    for b in reversed(blocks[-limit:]):
        first = b.splitlines()[0]
        rest = " ".join(l.strip() for l in b.splitlines()[1:] if l.strip())[:160]
        print(f"  - {first}")
        if rest:
            print(f"    {rest}")
    return 0
