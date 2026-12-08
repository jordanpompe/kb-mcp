import base64
import json

from kb_mcp.config import Settings
from kb_mcp.connectors import claude_code, gmail, slack
from kb_mcp.store import Store


def b64(text):
    return base64.urlsafe_b64encode(text.encode()).decode()


def message(mid, sender, subject, body, ms, mime="text/plain"):
    return {"id": mid, "internalDate": str(ms), "snippet": body[:50], "labelIds": ["INBOX"],
            "payload": {"headers": [{"name": "From", "value": sender}, {"name": "To", "value": "me@example.com"},
                                    {"name": "Subject", "value": subject}],
                        "mimeType": mime, "body": {"data": b64(body)}}}


def test_gmail_thread_becomes_one_item_without_quoted_history():
    th = {"id": "t1", "messages": [
        message("m1", "Ana <ana@example.com>", "Roaster repair quote", "Can you come on the 21st?", 1760000000000),
        message("m2", "Tech <tech@example.com>", "Re: Roaster repair quote",
                "Yes, 9am works.\n\nOn Mon, Ana wrote:\n> Can you come on the 21st?", 1760003600000),
    ]}
    item = gmail.thread_item(th)
    assert item["title"] == "Roaster repair quote"
    assert item["text"].count("Can you come on the 21st?") == 1
    assert "Yes, 9am works." in item["text"]
    assert item["metadata"]["url"] == "https://mail.google.com/mail/u/0/#all/t1"
    assert item["metadata"]["messages"] == 2


def test_gmail_html_only_and_account_emails():
    html_th = {"id": "t2", "messages": [message("m", "a@x.com", "Hi", "<p>Hello <b>there</b></p><style>p{}</style>",
                                                1760000000000, mime="text/html")]}
    assert "Hello there" in gmail.thread_item(html_th)["text"]
    for subject in ("Your verification code", "Reset your password", "Réinitialisation de votre mot de passe"):
        assert gmail.thread_item({"id": "t3", "messages": [message("m", "a@x.com", subject, "123456", 1760000000000)]}) is None


def fake_slack(calls):
    data = {
        "auth.test": {"url": "https://acme.slack.com/"},
        "users.list": {"members": [{"id": "U1", "profile": {"real_name": "Ana"}}, {"id": "U2", "name": "marco"}]},
        "conversations.list": {"channels": [
            {"id": "C1", "name": "ops", "is_channel": True, "is_member": True},
            {"id": "C2", "name": "random", "is_channel": True, "is_member": False},
            {"id": "D1", "is_im": True, "user": "U2"},
        ]},
        ("conversations.history", "C1"): {"messages": [
            {"ts": "1760000000.000100", "user": "U1", "text": "Roaster #2 is down, <@U2> can you call the tech?",
             "reply_count": 1},
        ]},
        ("conversations.history", "D1"): {"messages": [{"ts": "1760000100.000200", "user": "U2", "text": "on it"}]},
        ("conversations.replies", "C1"): {"messages": [
            {"ts": "1760000000.000100", "user": "U1", "text": "parent"},
            {"ts": "1760000500.000300", "user": "U2", "text": "Booked for the 21st"},
        ]},
    }

    def get(method, token, **params):
        calls.append((method, params.get("channel")))
        return {"ok": True, **(data.get((method, params.get("channel"))) or data.get(method) or {})}

    return get


def test_slack_one_item_per_conversation_day(tmp_path):
    store, calls = Store(tmp_path / "kb.sqlite"), []
    settings = Settings(data_dir=tmp_path, slack_token="xoxp-test")
    assert slack.ingest(store, settings, get=fake_slack(calls)) == 2
    assert ("conversations.history", "C2") not in calls  # not a member: never read
    hit = store.search("roaster tech")[0]
    assert hit["title"].startswith("Slack #ops, ")
    assert hit["url"] == "https://acme.slack.com/archives/C1/p1760000000000100"
    text = store.fetch(hit["id"])["text"]
    assert "@marco can you call the tech?" in text and "↳" in text and "Booked for the 21st" in text


def test_claude_code_session_is_condensed(tmp_path):
    project = tmp_path / "projects" / "-home-me-shop"
    project.mkdir(parents=True)
    lines = [
        {"type": "user", "timestamp": "2026-11-01T09:00:00Z", "cwd": "/home/me/shop", "gitBranch": "main",
         "message": {"content": "<system-reminder>ignore me</system-reminder>Fix the label printer plugin"}},
        {"type": "assistant", "timestamp": "2026-11-01T09:00:05Z", "message": {"content": [
            {"type": "text", "text": "Updating the plugin."},
            {"type": "tool_use", "name": "Bash", "input": {"command": "plugin update labels", "description": "Update"}},
        ]}},
        {"type": "user", "timestamp": "2026-11-01T09:00:09Z", "message": {"content": [
            {"type": "tool_result", "content": "updated to 4.2 with token=sk-ant-api03-abcdefghijklmnopqrstuvwx"}]}},
        {"type": "ai-title", "aiTitle": "Fix label printer plugin"},
    ]
    (project / "s1.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n")
    store = Store(tmp_path / "kb.sqlite")
    settings = Settings(data_dir=tmp_path, claude_projects_dir=tmp_path / "projects", claude_code_enabled=True)
    assert claude_code.ingest(store, settings) == 1
    assert claude_code.ingest(store, settings) == 0  # unchanged file is skipped
    doc = store.fetch("claude-code:s1")
    assert doc["title"] == "Fix label printer plugin"
    assert "ignore me" not in doc["text"]
    assert "TOOL Bash: plugin update labels" in doc["text"]
    assert "sk-ant" not in doc["text"]
