"""Settings come from environment variables, then from a .env file in the working directory."""

import os
from dataclasses import dataclass, field
from pathlib import Path


def load_dotenv(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.is_file():
        return env
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if value[:1] in ('"', "'") and value.count(value[0]) >= 2:
            value = value[1:value.index(value[0], 1)]
        else:
            value = value.split(" #", 1)[0].strip()
        env[key.strip()] = value
    return env


def _split(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").replace(";", ",").split(",") if v.strip()]


@dataclass
class Settings:
    data_dir: Path
    files_dir: Path | None = None
    files_base_url: str | None = None
    icon_file: Path | None = None       # PNG, SVG or ICO shown as the server's icon in the apps
    # public URL of the server, e.g. https://kb.example.com (needed for sign-in)
    base_url: str | None = None
    # sign-in: "github", "google" or "microsoft" (picked from whichever client id is set if not given)
    auth_provider: str | None = None
    github_client_id: str | None = None
    github_client_secret: str | None = None
    google_client_id: str | None = None
    google_client_secret: str | None = None
    microsoft_client_id: str | None = None
    microsoft_client_secret: str | None = None
    microsoft_tenant_id: str | None = None
    microsoft_api_scope: str = "read"   # the scope defined under "Expose an API" in the Entra app
    # who may sign in: GitHub user ids or usernames, or email addresses (Google, Microsoft)
    allowed_users: list[str] = field(default_factory=list)
    # whole email domains (Google Workspace, Microsoft 365), e.g. example.com
    allowed_domains: list[str] = field(default_factory=list)
    allowed_redirect_uris: list[str] = field(default_factory=list)
    jwt_signing_key: str | None = None
    storage_encryption_key: str | None = None
    gdrive_folders: list[str] = field(default_factory=list)   # Drive folder ids or links
    gdrive_service_account_file: Path | None = None             # else `kb-mcp gdrive-auth` (your account)
    slack_token: str | None = None
    slack_scope: str = "public"         # public | private | all (all adds DMs: personal use only)
    slack_channels: list[str] = field(default_factory=list)   # only these channel names or ids
    gmail_exclude: str = "-in:spam -in:trash -in:chats -category:promotions -category:social"
    claude_projects_dir: Path = Path("~/.claude/projects").expanduser()
    claude_code_enabled: bool = False   # opt-in: sessions hold a lot of private context
    slack_first_run_days: int = 180
    gmail_first_run_days: int = 365

    @property
    def gmail_token_path(self) -> Path:
        return self.data_dir / "gmail_token.json"

    @property
    def gdrive_token_path(self) -> Path:
        return self.data_dir / "gdrive_token.json"

    @property
    def google_credentials_path(self) -> Path:
        return self.data_dir / "google_credentials.json"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "kb.sqlite"

    @property
    def auth_enabled(self) -> bool:
        return self.auth_provider is not None

    @classmethod
    def load(cls, env: dict[str, str] | None = None, dotenv: Path | None = None) -> "Settings":
        merged = load_dotenv(dotenv or Path.cwd() / ".env")
        merged.update({k: v for k, v in (os.environ if env is None else env).items() if v})

        def get(name: str, default: str | None = None) -> str | None:
            return merged.get(name) or default

        files_dir = get("KB_FILES_DIR")
        settings = cls(
            data_dir=Path(get("KB_DATA_DIR", "./data")).expanduser(),
            files_dir=Path(files_dir).expanduser() if files_dir else None,
            files_base_url=get("KB_FILES_BASE_URL"),
            icon_file=Path(get("KB_ICON_FILE")).expanduser() if get("KB_ICON_FILE") else None,
            base_url=(get("KB_BASE_URL") or "").rstrip("/") or None,
            github_client_id=get("GITHUB_CLIENT_ID"),
            github_client_secret=get("GITHUB_CLIENT_SECRET"),
            google_client_id=get("GOOGLE_CLIENT_ID"),
            google_client_secret=get("GOOGLE_CLIENT_SECRET"),
            microsoft_client_id=get("MICROSOFT_CLIENT_ID"),
            microsoft_client_secret=get("MICROSOFT_CLIENT_SECRET"),
            microsoft_tenant_id=get("MICROSOFT_TENANT_ID"),
            microsoft_api_scope=get("MICROSOFT_API_SCOPE", "read"),
            # KB_ALLOWED_GITHUB_USERS is the older name of KB_ALLOWED_USERS
            allowed_users=[u.lower() for u in _split(get("KB_ALLOWED_USERS")) + _split(get("KB_ALLOWED_GITHUB_USERS"))],
            allowed_domains=[d for d in (d.lower().lstrip("@") for d in _split(get("KB_ALLOWED_DOMAINS"))) if d],
            allowed_redirect_uris=_split(get("KB_ALLOWED_REDIRECT_URIS")),
            jwt_signing_key=get("KB_JWT_SIGNING_KEY"),
            storage_encryption_key=get("KB_STORAGE_ENCRYPTION_KEY"),
            gdrive_folders=_split(get("KB_GDRIVE_FOLDERS")),
            gdrive_service_account_file=(Path(get("KB_GDRIVE_SERVICE_ACCOUNT_FILE")).expanduser()
                                         if get("KB_GDRIVE_SERVICE_ACCOUNT_FILE") else None),
            slack_token=get("SLACK_USER_TOKEN"),
            slack_scope=(get("KB_SLACK_SCOPE") or "public").lower(),
            slack_channels=_split(get("KB_SLACK_CHANNELS")),
        )
        # Picked from a full client id + secret pair, so a stray GOOGLE_CLIENT_ID in the shell for another
        # tool doesn't turn sign-in on. Set KB_AUTH_PROVIDER to be explicit.
        settings.auth_provider = (get("KB_AUTH_PROVIDER") or "").lower() or next(
            (name for name in ("github", "google", "microsoft")
             if getattr(settings, f"{name}_client_id") and getattr(settings, f"{name}_client_secret")), None)
        if get("GMAIL_EXCLUDE") is not None:
            settings.gmail_exclude = get("GMAIL_EXCLUDE") or ""
        settings.claude_code_enabled = (get("KB_CLAUDE_CODE") or "").lower() in ("1", "true", "yes", "on")
        settings.slack_first_run_days = int(get("KB_SLACK_FIRST_RUN_DAYS", "180"))
        settings.gmail_first_run_days = int(get("KB_GMAIL_FIRST_RUN_DAYS", "365"))
        if get("CLAUDE_PROJECTS_DIR"):
            settings.claude_projects_dir = Path(get("CLAUDE_PROJECTS_DIR")).expanduser()
        return settings
