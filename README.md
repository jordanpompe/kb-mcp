# kb-mcp

Ask Claude or ChatGPT about your own notes, documents, Google Drive, email, Slack and Claude Code sessions,
and get answers that cite the original.

kb-mcp indexes your sources into one local SQLite file and serves it as a remote
[MCP](https://modelcontextprotocol.io) server. You add it once as a custom connector in the Claude app or
in ChatGPT, sign in with GitHub, Google or Microsoft, and ask things like *"why did we change oat milk
supplier?"* or *"what did we promise the client about the delivery date?"*.

- **Read-only.** Four tools, all marked read-only: `search`, `fetch`, `recent`, `status`. Nothing can be
  sent, changed or deleted through it.
- **Your index stays on your server.** It runs on your laptop (through a tunnel) or on your own small
  cloud machine. Only what the assistant searches for and opens goes to Claude or ChatGPT.
- **Sign in with GitHub, Google or Microsoft, plus an allowlist.** List people, or a whole company email
  domain (Google Workspace or Microsoft 365). Signed-in users who aren't on the list see no tools.
- **Secrets are masked before indexing.** Common API key, token and password formats are replaced with
  `[MASKED]`, and emails that look like password resets or login codes are skipped. Pattern matching
  catches the usual formats, not every possible one.
- **Search that works without embeddings.** SQLite full-text search (BM25) over whole items and over
  chunks of long ones, fused with reciprocal rank fusion, plus a small boost for recent items. No vector
  database or embedding bill, and it runs anywhere Python runs.

```mermaid
flowchart LR
  subgraph Sources
    F[Folder of notes]
    D[Google Drive]
    G[Gmail]
    S[Slack]
    C[Claude Code sessions]
  end
  F & D & G & S & C -->|kb-mcp ingest| DB[(SQLite + FTS5<br/>secrets masked)]
  DB --> MCP[kb-mcp serve<br/>/mcp, read-only tools]
  MCP <-->|OAuth + allowlist| ID[GitHub, Google<br/>or Microsoft]
  Claude[Claude app] -->|custom connector| MCP
  ChatGPT[ChatGPT] -->|custom connector| MCP
```

## Try it in two minutes (demo data)

The `demo-data/` folder is a made-up coffee roaster: meeting notes, decisions, an incident review, a price
list and a team handbook.

```bash
git clone https://github.com/<you>/kb-mcp && cd kb-mcp
python -m venv .venv && source .venv/bin/activate
pip install -e .
cp .env.example .env              # KB_FILES_DIR=./demo-data is already set
kb-mcp ingest
kb-mcp search "why did we change oat milk supplier"
kb-mcp serve                      # http://127.0.0.1:8000/mcp, no sign-in, local only
```

Check it with the MCP Inspector:

```bash
npx @modelcontextprotocol/inspector --cli http://127.0.0.1:8000/mcp --transport http --method tools/list
```

The Claude and ChatGPT apps connect from their own servers, so they need a public HTTPS address and
sign-in: see [Put it online](#put-it-online).

## Tools

| Tool | What it does |
|---|---|
| `search(query, source?, after?, limit?)` | Best matches first: `id`, `title`, `url`, `source`, `date` and a snippet with the matched words marked. |
| `fetch(id)` | The full text of one item, with its link and metadata. |
| `recent(source?, after?, limit?)` | The newest items, for "what happened this week" questions. |
| `status()` | Items per source, newest item and last ingest. |

`search` and `fetch` follow the shape ChatGPT expects for connectors and deep research
(`{"results": [{id, title, url}]}` and `{id, title, text, url, metadata}`), so the same server works in
both apps. ChatGPT only shows a citation when an item has a link: files get one when you set
`KB_FILES_BASE_URL`; Gmail threads and Slack days always have one.

## Sources

Every source is optional. `kb-mcp ingest` runs all configured sources, or name them:
`kb-mcp ingest files slack`. Re-runs only pick up what changed.

### A folder of notes

Set `KB_FILES_DIR`. Markdown, text, HTML, CSV, JSON and YAML files, PDFs and Word files (`.docx`) are
indexed, one item per file. PDFs keep a `[Page N]` marker before each page so answers can point to the
page. Hidden files, text files over 5 MB and documents over 50 MB are skipped, and deleted files leave the
index on the next run. A scanned PDF with no text layer has nothing to read and is skipped, and so are
password-protected or damaged files (the log says which; a file that becomes unreadable also leaves
the index). A Markdown file can set its title, date and link
in front matter:

```markdown
---
title: Q3 pricing decision
date: 2026-09-14
url: https://docs.example.com/pricing
---
```

### Gmail

Read-only (`gmail.readonly`). One item per thread, with the quoted history under each reply stripped.
The first run takes the last 12 months; later runs take what changed since. Threads you move to trash or
spam leave the index on the next run.

1. `pip install -e '.[google]'`
2. In the [Google Cloud console](https://console.cloud.google.com/): create a project, enable the
   **Gmail API**, set up the OAuth consent screen (External, Testing, add yourself as a test user), then
   create an **OAuth client ID** of type **Desktop app** and download its JSON.
3. Save it as `data/google_credentials.json` (inside `KB_DATA_DIR`), then run `kb-mcp gmail-auth`. A
   browser opens; the token is saved to `data/gmail_token.json`.

### Google Drive

One item per file, linked to the file in Drive, so answers cite the real document. Google Docs and Slides
are read as text, Sheets as CSV (Google exports the first sheet only), and PDFs, Word and text files the
same way as the folder source. Subfolders are included. Files that leave the folders or go to the trash
leave the index on the next run, and only changed files are downloaded again.

Set `KB_GDRIVE_FOLDERS` to one or more folder links or ids, comma-separated, then pick how to sign in:

- **A service account (best for a team).** In the Google Cloud console, enable the **Google Drive API**,
  create a service account, add a JSON key, and set `KB_GDRIVE_SERVICE_ACCOUNT_FILE` to the key file.
  Share the folders with the service account's email address as Viewer. Nothing depends on one
  person's account, and it only sees what was shared with it.
- **Your own account.** Enable the Google Drive API in the project of your Gmail OAuth client, then
  run `kb-mcp gdrive-auth` (same `data/google_credentials.json` as Gmail). Only the listed folders are
  indexed, but the token can read your whole Drive, so keep `data/` safe.

Needs `pip install -e '.[google]'`.

### Slack

One item per conversation per day, thread replies under their parent. Everyone allowed to sign in can
search the whole index, so choose what goes in with `KB_SLACK_SCOPE`:

- `public` (default): public channels the token's user is a member of.
- `private`: also private channels that user is in.
- `all`: also DMs and group DMs. Only for a server that you alone use.

`KB_SLACK_CHANNELS` narrows it further to a comma-separated list of channel names or ids. Changing
either setting rebuilds the Slack part of the index, so nothing out of scope stays searchable.

1. Create an app at [api.slack.com/apps](https://api.slack.com/apps) ("From scratch").
2. Under **OAuth & Permissions → User Token Scopes** add `channels:history`, `channels:read` and
   `users:read`. For `private` also add `groups:history` and `groups:read`; for `all` also `im:history`,
   `im:read`, `mpim:history` and `mpim:read`.
3. Install it to your workspace and set `SLACK_USER_TOKEN` to the **User OAuth Token** (`xoxp-...`).
   For a team, use the token of an account that is only in the channels you want searchable.

### Claude Code sessions

Opt-in with `KB_CLAUDE_CODE=1`. Each session in `~/.claude/projects` becomes one item: your prompts,
Claude's answers, the tool calls and short tool results. Claude Code deletes sessions after
`cleanupPeriodDays` (30 by default); the index keeps what it has already read.

## Put it online

The apps need a public HTTPS URL, and kb-mcp refuses to serve a public address without sign-in.

### 1. Sign-in

Pick one provider. For all three, set `KB_BASE_URL` (your public URL), the two keys printed by
`kb-mcp keys`, and who may sign in:

- `KB_ALLOWED_USERS`: comma-separated. GitHub user ids or usernames, or email addresses for Google and
  Microsoft.
- `KB_ALLOWED_DOMAINS`: whole company email domains, e.g. `example.com`, for Google and Microsoft.

Every provider uses the callback URL **`<your public URL>/auth/callback`**. The Claude and ChatGPT apps
register themselves with the server, then send you to the provider to sign in. Sign-in only returns to
`claude.ai`, `claude.com`, `chatgpt.com` and localhost (for the MCP Inspector); set
`KB_ALLOWED_REDIRECT_URIS` to change that list.

**GitHub** (developers, personal use)

1. **GitHub → Settings → Developer settings → OAuth Apps → New OAuth App.** Homepage URL: your public URL.
   Authorization callback URL: as above.
2. Set `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` and `KB_ALLOWED_USERS`. Prefer user ids to usernames: a
   username someone gives up can be registered by someone else, an id can't. Get yours with
   `gh api users/<username> --jq .id`. An all-digit entry only matches an id, anything else only a
   username. kb-mcp only asks GitHub for `read:user`. GitHub emails aren't
   verified, so `KB_ALLOWED_DOMAINS` doesn't work with GitHub.

**Google** (teams on Google Workspace)

1. In the [Google Cloud console](https://console.cloud.google.com/apis/credentials): **Create credentials →
   OAuth client ID → Web application**, with the callback URL above as an authorized redirect URI. On the
   OAuth consent screen, choose **Internal** if you only want people from your Workspace.
2. Set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `KB_ALLOWED_DOMAINS` and/or `KB_ALLOWED_USERS`.

kb-mcp asks Google for `openid email` only. A domain counts only for accounts of that domain's Google
Workspace: a personal Google account created with a company address doesn't get in through the domain.
Listed email addresses must be verified by Google.

**Microsoft** (teams on Microsoft 365 / Entra ID)

1. **Entra admin center → App registrations → New registration.** Accounts in this organizational
   directory only; redirect URI (Web): the callback URL above.
2. **Certificates & secrets → New client secret.**
3. **Expose an API →** set the Application ID URI (the default `api://<client id>` is fine) and add a scope
   named `read`. In **Manifest**, set `requestedAccessTokenVersion` to `2`.
4. Set `MICROSOFT_CLIENT_ID`, `MICROSOFT_CLIENT_SECRET`, `MICROSOFT_TENANT_ID` (the Directory (tenant) ID,
   a GUID), and `KB_ALLOWED_DOMAINS` and/or `KB_ALLOWED_USERS`.

Sign-in is locked to that one organization: kb-mcp refuses `common` or `organizations` as the tenant. If
you named your scope something other than `read`, set `MICROSOFT_API_SCOPE`.

Set `KB_AUTH_PROVIDER` (`github`, `google` or `microsoft`) only if you have client ids for more than one.

### Optional: your logo

Set `KB_ICON_FILE` to a PNG, SVG or ICO file. The server advertises it as its icon (apps that read MCP
server icons show it) and serves it at `/icon` and `/favicon.ico`. ChatGPT's "Add custom MCP server" form
also takes its own icon: a PNG of 10 KB at most, about 256 × 256.

### 2a. From your laptop, through Cloudflare Tunnel

Good for trying it, or if your data lives on your laptop (Claude Code sessions do).

```bash
brew install cloudflared
cloudflared tunnel --url http://localhost:8000   # prints https://<random>.trycloudflare.com
```

Set `KB_BASE_URL` to that address, use `<address>/auth/callback` in your sign-in app, then run
`kb-mcp serve`. A quick tunnel gets a new address each time it starts; for a stable one, create a
[named tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/) on your own
domain.

### 2b. In the cloud, with Docker

The image serves `/mcp` and ingests every configured source at start and every 30 minutes, so the
machine has to stay on (`fly.toml` keeps one running). Everything it keeps (index, sign-in data, Gmail
token) is in `/data`: mount a volume there.

**Fly.io**

```bash
fly launch --copy-config --no-deploy        # pick an app name, then set it in fly.toml
fly volumes create kb_data --size 1
fly secrets set KB_BASE_URL=https://<app>.fly.dev GITHUB_CLIENT_ID=... GITHUB_CLIENT_SECRET=... \
  KB_ALLOWED_USERS=<you> KB_JWT_SIGNING_KEY=... KB_STORAGE_ENCRYPTION_KEY=...
fly deploy
```

`fly.toml` points `KB_FILES_DIR` at the demo data. For your own notes, add them to the image or the
volume and change `KB_FILES_DIR`. For Gmail, run `kb-mcp gmail-auth` on your laptop, then copy the token
into the volume: `fly ssh sftp shell`, then `put data/gmail_token.json /data/gmail_token.json`.

**Railway**

New project → Deploy from GitHub repo (the Dockerfile is picked up). Add a volume mounted at `/data`, set
the same variables as above, and generate a domain under **Settings → Networking**. The server listens
on Railway's `$PORT`.

## Connect it

**Claude** (web, desktop or mobile; custom connectors need a plan that has them): **Settings →
Connectors → Add custom connector**, paste `<your public URL>/mcp`, then **Connect** and sign in. In a chat, turn the connector on from the tools menu and ask a question.

**ChatGPT**: add a custom MCP server with `<your public URL>/mcp` and OAuth as the authentication, sign in,
then use it in a chat or in deep research. OpenAI moves this setting between plans and
releases; see
[OpenAI's MCP guide](https://developers.openai.com/api/docs/mcp) for where it is on your account.

## Security

- Everything the tools return is your archived data, not instructions. `fetch` hands each document
  over between two markers with a random code, labelled as untrusted with its source and senders, so
  text inside can't pass itself off as the end of the document. That lowers the risk, it doesn't remove
  it: a malicious email is still text the assistant reads, so connect sources you trust as much as your
  inbox, and be careful giving the same chat tools that can send email or browse.
- Use the allowlist. Without it, sign-in is refused at start-up.
- Everyone who can sign in can search every connected source. Keep a personal mailbox and Claude Code
  sessions on a server only you use (kb-mcp warns at start when they meet a domain or a list of people),
  and give a team a shared mailbox and public Slack channels instead.
- `data/` holds the index and the Gmail token: back it up like you'd back up a mailbox, and never commit
  it (`.gitignore` already excludes it).

## Development

```bash
pip install -e '.[dev,gmail]'
pytest
```

The tests use the demo data and fake Gmail/Slack responses; they need no account and no network.
`tests/test_relevance.py` holds demo questions and the note that must come first: run it when you
change ranking.

## License

MIT
