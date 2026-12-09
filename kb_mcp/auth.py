"""Sign in with GitHub, Google or Microsoft, and only let listed people in.

FastMCP's providers do the OAuth dance for the Claude and ChatGPT apps (they register themselves
as clients, then send the user to GitHub, Google or Microsoft). The allowlist runs on every MCP
request: a signed-in user who isn't listed sees no tools and can call none.

Who counts as listed:
- GitHub: a numeric user id or a username in KB_ALLOWED_USERS. GitHub emails aren't checked:
  they aren't verified, so KB_ALLOWED_DOMAINS doesn't apply.
- Google: a verified email in KB_ALLOWED_USERS, or a Google Workspace account of a domain in
  KB_ALLOWED_DOMAINS. A personal Google account made with a company address doesn't count as the
  domain: only the company's own Workspace does.
- Microsoft: sign-in is locked to one organization (MICROSOFT_TENANT_ID), then an email in
  KB_ALLOWED_USERS or a domain in KB_ALLOWED_DOMAINS.
"""

from pathlib import Path

from cryptography.fernet import Fernet
from fastmcp.server.auth import AuthContext, OAuthProvider
from fastmcp.server.middleware import AuthMiddleware
from key_value.aio.stores.filetree import FileTreeStore
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper

from .config import Settings

PROVIDERS = ("github", "google", "microsoft")
# Tenant values that let any Microsoft organization (or personal account) sign in.
MULTI_TENANT = {"common", "organizations", "consumers"}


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


def _is_true(value) -> bool:
    return value is True or str(value).lower() == "true"


def _identity(claims: dict, provider: str, tenant_id: str | None) -> tuple[set[str], str | None]:
    """(names the user may be listed under, email domain they prove), from the provider's claims."""
    def clean(*values) -> set[str]:
        return {str(v).strip().lower() for v in values if v and str(v).strip()}

    if provider == "google":
        names = clean(claims.get("sub"))
        email = str(claims.get("email") or "").lower()
        if not (email and _is_true(claims.get("email_verified"))):
            return names, None
        names.add(email)
        hosted_domain = str((claims.get("google_user_data") or {}).get("hd") or "").lower()
        domain = hosted_domain if hosted_domain and email.endswith("@" + hosted_domain) else None
        return names, domain

    if provider == "microsoft":
        if not tenant_id or str(claims.get("tid") or "").lower() != tenant_id.lower():
            return set(), None
        # Guests from other organizations carry this tenant's tid too: they never get in. The `email`
        # claim is ignored: Microsoft documents it as unverified and editable.
        upn = str(claims.get("upn") or "")
        if "#ext#" in upn.lower() or claims.get("acct") == 1 or str(claims.get("acct")) == "1":
            return set(), None
        idp = str(claims.get("idp") or "").lower()   # set when the account comes from elsewhere (guests)
        if idp and tenant_id.lower() not in idp:
            return set(), None
        names = clean(claims.get("oid"), claims.get("preferred_username"), upn)
        login = str(claims.get("preferred_username") or "").lower()
        return names, login.rsplit("@", 1)[1] if "@" in login else None

    # GitHub usernames can be all digits, so an id and a username never match each other: a username
    # equal to someone's (public) numeric id must not get in as that person.
    user_id, login = str(claims.get("sub") or "").strip(), str(claims.get("login") or "").strip().lower()
    names = {f"id:{user_id}"} if user_id else set()
    if login:
        names.add(f"login:{login}")
    return names, None


def _looks_like_guid(value: str) -> bool:
    import uuid

    try:
        return str(uuid.UUID(value)) == value.lower()
    except ValueError:
        return False


def allowlist_check(allowed_users: list[str], allowed_domains: list[str] = (), provider: str = "github",
                    tenant_id: str | None = None):
    users = {u.strip().lower() for u in allowed_users if u.strip()}
    if provider == "github":   # an all-digit entry is a user id, anything else a username
        users = {f"id:{u}" if u.isdigit() else f"login:{u}" for u in users}
    domains = {d.lower().lstrip("@") for d in allowed_domains}

    def user_is_allowed(ctx: AuthContext) -> bool:
        if ctx.token is None:
            return False
        names, domain = _identity(ctx.token.claims or {}, provider, tenant_id)
        return bool(names & users) or (domain is not None and domain in domains)

    return user_is_allowed


def _storage(settings: Settings) -> FernetEncryptionWrapper:
    storage_dir = Path(settings.data_dir) / "oauth"
    storage_dir.mkdir(parents=True, exist_ok=True)
    return FernetEncryptionWrapper(
        key_value=FileTreeStore(data_directory=storage_dir),
        fernet=Fernet(settings.storage_encryption_key.encode()),
    )


def build_auth(settings: Settings) -> tuple[OAuthProvider | None, list]:
    """(auth provider, middleware) for create_server. (None, []) when sign-in isn't configured."""
    provider_name = settings.auth_provider
    if provider_name is None:
        return None, []
    if provider_name not in PROVIDERS:
        raise AuthConfigError(f"KB_AUTH_PROVIDER must be one of {', '.join(PROVIDERS)}, not {provider_name!r}")

    prefix = provider_name.upper()
    needed = [
        (f"{prefix}_CLIENT_ID", getattr(settings, f"{provider_name}_client_id")),
        (f"{prefix}_CLIENT_SECRET", getattr(settings, f"{provider_name}_client_secret")),
        ("KB_BASE_URL", settings.base_url),
        ("KB_ALLOWED_USERS or KB_ALLOWED_DOMAINS", settings.allowed_users or settings.allowed_domains),
        ("KB_JWT_SIGNING_KEY", settings.jwt_signing_key),
        ("KB_STORAGE_ENCRYPTION_KEY", settings.storage_encryption_key),
    ]
    if provider_name == "microsoft":
        needed.append(("MICROSOFT_TENANT_ID", settings.microsoft_tenant_id))
    missing = [name for name, value in needed if not value]
    if missing:
        raise AuthConfigError(
            f"Sign-in with {provider_name} is on but these are missing: " + ", ".join(missing)
            + ". Run `kb-mcp keys` for the two keys. Without an allowlist anyone with an account could read your data."
        )
    if provider_name == "github" and settings.allowed_domains:
        raise AuthConfigError("KB_ALLOWED_DOMAINS needs Google or Microsoft sign-in: GitHub emails aren't verified. "
                              "List GitHub user ids in KB_ALLOWED_USERS instead.")
    if provider_name == "microsoft" and not _looks_like_guid(settings.microsoft_tenant_id):
        hint = (" That value would let any Microsoft account try to sign in."
                if settings.microsoft_tenant_id.lower() in MULTI_TENANT else "")
        raise AuthConfigError("MICROSOFT_TENANT_ID must be your organization's Directory (tenant) ID, a GUID like "
                              f"0e1f2a3b-4c5d-6e7f-8091-a2b3c4d5e6f7, not {settings.microsoft_tenant_id!r}.{hint}")

    common = dict(
        base_url=settings.base_url,
        allowed_client_redirect_uris=settings.allowed_redirect_uris or DEFAULT_REDIRECT_URIS,
        jwt_signing_key=settings.jwt_signing_key,
        client_storage=_storage(settings),
    )
    if provider_name == "github":
        from fastmcp.server.auth.providers.github import GitHubProvider

        provider = GitHubProvider(client_id=settings.github_client_id, client_secret=settings.github_client_secret,
                                  required_scopes=["read:user"], **common)
    elif provider_name == "google":
        from fastmcp.server.auth.providers.google import GoogleProvider

        provider = GoogleProvider(client_id=settings.google_client_id, client_secret=settings.google_client_secret,
                                  required_scopes=["openid", "email"], **common)
    else:
        from fastmcp.server.auth.providers.azure import AzureProvider

        provider = AzureProvider(client_id=settings.microsoft_client_id,
                                 client_secret=settings.microsoft_client_secret,
                                 tenant_id=settings.microsoft_tenant_id.lower(),  # Entra's issuer is lower-case
                                 required_scopes=[settings.microsoft_api_scope, "openid", "profile", "email"],
                                 **common)
    check = allowlist_check(settings.allowed_users, settings.allowed_domains, provider_name,
                            settings.microsoft_tenant_id)
    return provider, [AuthMiddleware(auth=check)]
