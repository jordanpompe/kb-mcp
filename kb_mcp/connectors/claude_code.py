"""Claude Code sessions (~/.claude/projects/*/*.jsonl), condensed to what was asked, said, run and returned.

Opt-in with KB_CLAUDE_CODE=1: sessions hold a lot of private context. Claude Code deletes old sessions
after `cleanupPeriodDays` (30 by default); the index keeps them, so raise that setting if you want the
originals too.
"""

import json
import re
from datetime import datetime
from pathlib import Path

from ..config import Settings
from ..safety import mask_secrets
from ..store import Store, iso, text_hash
from ._util import local, trunc

NAME = "claude-code"
SYSTEM_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)


def _tool_summary(name: str, inp) -> str:
    if not isinstance(inp, dict):
        return trunc(str(inp), 300)
    if name == "Bash":
        desc = inp.get("description")
        return trunc(inp.get("command", ""), 1500) + (f"   # {desc}" if desc else "")
    if name == "Edit":
        return (f"{inp.get('file_path', '')}\n      - {trunc(inp.get('old_string', ''), 300)}"
                f"\n      + {trunc(inp.get('new_string', ''), 600)}")
    if name == "Write":
        return f"{inp.get('file_path', '')}\n      {trunc(inp.get('content', ''), 400)}"
    if name in ("Read", "NotebookEdit"):
        return inp.get("file_path") or inp.get("notebook_path") or ""
    if name in ("Grep", "Glob"):
        return f"{inp.get('pattern', '')} {inp.get('path') or ''}".strip()
    if name == "WebFetch":
        return f"{inp.get('url', '')} {trunc(inp.get('prompt', ''), 200)}"
    if name == "WebSearch":
        return inp.get("query", "")
    if name in ("Agent", "Task"):
        return f"{inp.get('description', '')}: {trunc(inp.get('prompt', ''), 800)}"
    if name == "Skill":
        return f"{inp.get('skill', '')} {inp.get('args') or ''}".strip()
    return trunc(json.dumps(inp, ensure_ascii=False), 500)


def _result_text(block: dict) -> str:
    content = block.get("content")
    if isinstance(content, list):
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    return content if isinstance(content, str) else ""


def parse_session(path: Path) -> dict:
    out, first_prompt, titles = [], None, {}
    first_ts = last_ts = cwd = branch = None
    turns = 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            t = d.get("type")
            if t in ("custom-title", "ai-title", "summary"):
                titles[t] = d.get("customTitle") or d.get("aiTitle") or d.get("summary")
                continue
            if t not in ("user", "assistant") or d.get("isSidechain") or d.get("isMeta"):
                continue
            ts = d.get("timestamp")
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else None
            if dt:
                first_ts = first_ts or dt
                last_ts = dt
            cwd = cwd or d.get("cwd")
            branch = d.get("gitBranch") or branch
            content = (d.get("message") or {}).get("content")
            blocks = [{"type": "text", "text": content}] if isinstance(content, str) else (content or [])
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt == "text":
                    text = b.get("text", "")
                    if t == "user":
                        text = SYSTEM_REMINDER.sub("", text).strip()
                        if not text:
                            continue
                        turns += 1
                        first_prompt = first_prompt or text
                        out.append(f"\n[{local(dt) if dt else ''}] USER: {trunc(text, 12000)}")
                    elif text.strip():
                        out.append(f"CLAUDE: {trunc(text.strip(), 8000)}")
                elif bt == "tool_use":
                    out.append(f"  TOOL {b.get('name')}: {_tool_summary(b.get('name'), b.get('input'))}")
                elif bt == "tool_result":
                    err = bool(b.get("is_error"))
                    res = _result_text(b).strip()
                    if res:
                        out.append(f"  RESULT{' (error)' if err else ''}: {trunc(res, 2000 if err else 600)}")
    title = titles.get("custom-title") or titles.get("ai-title") or titles.get("summary")
    first_line = (first_prompt or "").splitlines()[0] if first_prompt else ""
    return {
        "text": "\n".join(out).strip(),
        "title": title or trunc(first_line, 80) or "(untitled session)",
        "first_prompt": first_prompt or "",
        "first_ts": first_ts, "last_ts": last_ts, "cwd": cwd, "branch": branch, "turns": turns,
    }


def ingest(store: Store, settings: Settings) -> int:
    root = settings.claude_projects_dir
    if not root.is_dir():
        raise RuntimeError(f"no Claude Code projects folder at {root}")
    written = 0
    for path in sorted(root.glob("*/*.jsonl")):
        st = path.stat()
        mark = f"{st.st_mtime_ns}:{st.st_size}"
        with store.connect() as conn:
            if store.get_state(conn, NAME, f"file:{path}") == mark:
                continue
            s = parse_session(path)
            sid = path.stem
            if s["text"] and s["last_ts"]:
                h = text_hash(mask_secrets(s["text"]))
                # bookkeeping-only changes (titles, metadata lines) don't rewrite the item
                if store.get_state(conn, NAME, f"item:{sid}") != h:
                    where = s["cwd"] or path.parent.name
                    head = (f"Claude Code session in {where}" + (f" (branch {s['branch']})" if s["branch"] else "")
                            + f", {local(s['first_ts'])} → {local(s['last_ts'])}, {s['turns']} prompts.\n"
                            f"First request: {trunc(s['first_prompt'], 1500)}")
                    store.put_item(conn, NAME, sid, ts=iso(s["last_ts"]), title=s["title"], text=s["text"], head=head,
                                   metadata={"path": str(path), "cwd": s["cwd"], "git_branch": s["branch"],
                                             "started": iso(s["first_ts"]), "turns": s["turns"]})
                    store.set_state(conn, NAME, f"item:{sid}", h)
                    written += 1
            store.set_state(conn, NAME, f"file:{path}", mark)
    return written
