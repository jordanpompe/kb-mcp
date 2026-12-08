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
    github_client_id: str | None = None
    github_client_secret: str | None = None
    allowed_github_users: list[str] = field(default_factory=list)
    allowed_redirect_uris: list[str] = field(default_factory=list)
    jwt_signing_key: str | None = None
    storage_encryption_key: str | None = None
    slack_token: str | None = None
    gmail_exclude: str = "-in:spam -in:trash -in:chats -category:promotions -category:social"
    claude_projects_dir: Path = Path("~/.claude/projects").expanduser()
    claude_code_enabled: bool = False   # opt-in: sessions hold a lot of private context
    slack_first_run_days: int = 180
    gmail_first_run_days: int = 365

    @property
    def gmail_token_path(self) -> Path:
        return self.data_dir / "gmail_token.json"

    @property
    def google_credentials_path(self) -> Path:
        return self.data_dir / "google_credentials.json"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "kb.sqlite"

    @property
    def auth_enabled(self) -> bool:
        return bool(self.github_client_id and self.github_client_secret)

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
            allowed_github_users=[u.lower() for u in _split(get("KB_ALLOWED_GITHUB_USERS"))],
            allowed_redirect_uris=_split(get("KB_ALLOWED_REDIRECT_URIS")),
            jwt_signing_key=get("KB_JWT_SIGNING_KEY"),
            storage_encryption_key=get("KB_STORAGE_ENCRYPTION_KEY"),
            slack_token=get("SLACK_USER_TOKEN"),
        )
        if get("GMAIL_EXCLUDE") is not None:
            settings.gmail_exclude = get("GMAIL_EXCLUDE") or ""
        settings.claude_code_enabled = (get("KB_CLAUDE_CODE") or "").lower() in ("1", "true", "yes", "on")
        settings.slack_first_run_days = int(get("KB_SLACK_FIRST_RUN_DAYS", "180"))
        settings.gmail_first_run_days = int(get("KB_GMAIL_FIRST_RUN_DAYS", "365"))
        if get("CLAUDE_PROJECTS_DIR"):
            settings.claude_projects_dir = Path(get("CLAUDE_PROJECTS_DIR")).expanduser()
        return settings
