"""Sign in with GitHub, and only let listed GitHub users in.

FastMCP's GitHub provider does the OAuth dance for the Claude and ChatGPT apps (they register
themselves as clients, then send the user to GitHub). The allowlist runs on every MCP request:
a signed-in GitHub user who isn't listed sees no tools and can call none.
"""

from pathlib import Path

from cryptography.fernet import Fernet
from fastmcp.server.auth import AuthContext
from fastmcp.server.auth.providers.github import GitHubProvider
from fastmcp.server.middleware import AuthMiddleware
from key_value.aio.stores.filetree import FileTreeStore
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper

from .config import Settings


class AuthConfigError(RuntimeError):
    pass


def new_keys() -> dict[str, str]:
    """Fresh values for the two keys sign-in needs. Run `kb-mcp keys` and put them in .env."""
    import secrets

    return {
        "KB_JWT_SIGNING_KEY": secrets.token_urlsafe(48),
        "KB_STORAGE_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }


# Where the Claude and ChatGPT apps (and local tools like the MCP Inspector) receive the sign-in.
DEFAULT_REDIRECT_URIS = [
    "https://claude.ai/*", "https://claude.com/*", "https://chatgpt.com/*",
    "http://localhost:*", "http://127.0.0.1:*",
]


def allowlist_check(allowed: list[str]):
    """Entries are GitHub numeric user ids (they survive renames: prefer them) or usernames."""
    allowed_set = {u.lower() for u in allowed}

    def github_user_is_allowed(ctx: AuthContext) -> bool:
        if ctx.token is None:
            return False
        login = str(ctx.token.claims.get("login") or "").lower()
        user_id = str(ctx.token.claims.get("sub") or "")
        return (bool(user_id) and user_id in allowed_set) or (bool(login) and login in allowed_set)

    return github_user_is_allowed


def build_auth(settings: Settings) -> tuple[GitHubProvider | None, list]:
    """(auth provider, middleware) for create_server. (None, []) when sign-in isn't configured."""
    if not settings.auth_enabled:
        return None, []
    missing = [name for name, value in (
        ("KB_BASE_URL", settings.base_url),
        ("KB_ALLOWED_GITHUB_USERS", settings.allowed_github_users),
        ("KB_JWT_SIGNING_KEY", settings.jwt_signing_key),
        ("KB_STORAGE_ENCRYPTION_KEY", settings.storage_encryption_key),
    ) if not value]
    if missing:
        raise AuthConfigError(
            "GitHub sign-in is on (GITHUB_CLIENT_ID is set) but these are missing: " + ", ".join(missing)
            + ". Run `kb-mcp keys` for the two keys. Without an allowlist any GitHub user could read your data."
        )
    storage_dir = Path(settings.data_dir) / "oauth"
    storage_dir.mkdir(parents=True, exist_ok=True)
    provider = GitHubProvider(
        client_id=settings.github_client_id,
        client_secret=settings.github_client_secret,
        base_url=settings.base_url,
        required_scopes=["read:user"],
        allowed_client_redirect_uris=settings.allowed_redirect_uris or DEFAULT_REDIRECT_URIS,
        jwt_signing_key=settings.jwt_signing_key,
        client_storage=FernetEncryptionWrapper(
            key_value=FileTreeStore(data_directory=storage_dir),
            fernet=Fernet(settings.storage_encryption_key.encode()),
        ),
    )
    return provider, [AuthMiddleware(auth=allowlist_check(settings.allowed_github_users))]
