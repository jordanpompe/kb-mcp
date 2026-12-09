from types import SimpleNamespace

import pytest
from fastmcp.client import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp.server.middleware import AuthMiddleware
from fastmcp.utilities.tests import run_server_async

from kb_mcp.auth import AuthConfigError, allowlist_check, build_auth, new_keys
from kb_mcp.config import Settings
from kb_mcp.server import create_server


def ctx(login, user_id="1"):
    token = None if login is None else SimpleNamespace(claims={"login": login, "sub": user_id})
    return SimpleNamespace(token=token, component=None)


def test_allowlist_check():
    check = allowlist_check(["Alice"])
    assert check(ctx("alice")) and check(ctx("ALICE"))
    assert not check(ctx("mallory"))
    assert not check(ctx(""))
    assert not check(ctx(None))


def test_allowlist_by_numeric_id_survives_a_rename():
    check = allowlist_check(["583231"])
    assert check(ctx("new-name", "583231"))
    assert not check(ctx("old-name-squatter", "999"))


def test_an_all_digit_username_is_not_the_user_with_that_id():
    # GitHub ids are public and usernames can be all digits: register "583231", still no entry
    assert not allowlist_check(["583231"])(ctx("583231", "99999999"))
    # and a listed username never matches someone whose id happens to be spelled the same
    assert not allowlist_check(["alice"])(ctx("mallory", "alice"))


def github_settings(tmp_path, **overrides):
    values = dict(data_dir=tmp_path, github_client_id="id", github_client_secret="secret",
                  base_url="https://kb.example.com", allowed_users=["alice"], auth_provider="github", **new_keys_lower())
    values.update(overrides)
    return Settings(**values)


def new_keys_lower():
    keys = new_keys()
    return {"jwt_signing_key": keys["KB_JWT_SIGNING_KEY"], "storage_encryption_key": keys["KB_STORAGE_ENCRYPTION_KEY"]}


def test_sign_in_is_off_without_github_app(tmp_path):
    assert build_auth(Settings(data_dir=tmp_path)) == (None, [])


@pytest.mark.parametrize("missing", ["allowed_users", "base_url", "jwt_signing_key", "storage_encryption_key",
                                     "github_client_secret"])
def test_sign_in_refuses_half_configured(tmp_path, missing):
    empty = [] if missing == "allowed_users" else None
    with pytest.raises(AuthConfigError):
        build_auth(github_settings(tmp_path, **{missing: empty}))


def test_sign_in_builds_a_github_provider(tmp_path):
    provider, middleware = build_auth(github_settings(tmp_path))
    assert type(provider).__name__ == "GitHubProvider"
    assert len(middleware) == 1


async def test_only_listed_users_reach_the_tools_over_http(settings, store):
    """Real HTTP server; a static verifier stands in for GitHub."""
    verifier = StaticTokenVerifier(tokens={
        "alice-token": {"client_id": "alice", "scopes": [], "login": "alice"},
        "mallory-token": {"client_id": "mallory", "scopes": [], "login": "mallory"},
    })
    mcp = create_server(settings, store, auth=verifier,
                        middleware=[AuthMiddleware(auth=allowlist_check(["alice"]))])
    async with run_server_async(mcp) as url:
        async with Client(StreamableHttpTransport(url, auth="alice-token")) as alice:
            assert {t.name for t in await alice.list_tools()} == {"search", "fetch", "recent", "status"}
            assert (await alice.call_tool("search", {"query": "oat milk"})).structured_content["results"]

        async with Client(StreamableHttpTransport(url, auth="mallory-token")) as mallory:
            assert await mallory.list_tools() == []
            with pytest.raises(ToolError):
                await mallory.call_tool("search", {"query": "oat milk"})

        with pytest.raises(Exception):
            async with Client(StreamableHttpTransport(url, auth="wrong-token")) as nobody:
                await nobody.list_tools()


# --- Google and Microsoft sign-in

TENANT = "0e1f2a3b-4c5d-6e7f-8091-a2b3c4d5e6f7"


def claims_ctx(claims):
    return SimpleNamespace(token=SimpleNamespace(claims=claims), component=None)


def google(email, verified=True, hd=None, sub="g-1"):
    return claims_ctx({"sub": sub, "email": email, "email_verified": verified,
                       "google_user_data": {"hd": hd} if hd else {}})


def microsoft(username, tid=TENANT, oid="m-1", **extra):
    return claims_ctx({"oid": oid, "tid": tid, "preferred_username": username, **extra})


def test_google_allows_listed_verified_emails():
    check = allowlist_check(["Priya@example.com"], provider="google")
    assert check(google("priya@example.com"))
    assert check(google("PRIYA@example.com", verified="true"))      # tokeninfo sends a string
    assert not check(google("priya@example.com", verified=False))
    assert not check(google("tom@example.com"))


def test_google_domain_needs_the_company_workspace():
    check = allowlist_check([], ["example.com"], provider="google")
    assert check(google("tom@example.com", hd="example.com"))
    # a personal Google account created with a company address is not the company's Workspace
    assert not check(google("tom@example.com", hd=None))
    assert not check(google("tom@example.com", hd="other.com"))
    assert not check(google("mallory@other.com", hd="other.com"))
    assert not check(google("tom@example.com", verified=False, hd="example.com"))


def test_microsoft_is_locked_to_one_tenant():
    check = allowlist_check(["ops@example.com"], ["example.com"], provider="microsoft", tenant_id=TENANT)
    assert check(microsoft("anna@example.com"))
    assert check(microsoft("OPS@example.com"))
    assert not check(microsoft("anna@other.com"))
    assert not check(microsoft("ops@example.com", tid="ffffffff-0000-0000-0000-000000000000"))
    assert not check(microsoft("ops@example.com", tid=None))


def test_microsoft_guests_and_the_email_claim_dont_count():
    check = allowlist_check(["ceo@example.com"], ["example.com", "example.onmicrosoft.com"],
                            provider="microsoft", tenant_id=TENANT)
    # a guest from a partner organization carries our tid; its admin can set any email on it
    assert not check(microsoft("mallory@partner.com", email="ceo@example.com"))
    assert not check(claims_ctx({"oid": "g", "tid": TENANT, "upn": "mallory_partner.com#EXT#@example.onmicrosoft.com"}))
    assert not check(microsoft("anna@example.com", acct=1))
    # even with a username in an allowed domain, a guest (#EXT#) stays out
    assert not check(microsoft("anna@example.com", upn="anna_example.com#EXT#@example.onmicrosoft.com"))
    # v2 tokens often carry neither upn nor acct: a guest still has idp, its home identity provider
    assert not check(microsoft("ceo@example.com", idp="https://sts.windows.net/ffffffff-0000-0000-0000-000000000000/"))
    assert not check(microsoft("anna@example.com", idp="live.com"))
    assert check(microsoft("anna@example.com", idp=f"https://sts.windows.net/{TENANT}/"))


def test_github_ignores_emails_and_domains():
    check = allowlist_check(["alice"], ["example.com"], provider="github")
    assert not check(claims_ctx({"login": "mallory", "sub": "9", "email": "mallory@example.com"}))


def test_settings_pick_the_provider_and_read_the_old_allowlist_name(tmp_path):
    s = Settings.load(env={"GOOGLE_CLIENT_ID": "g", "GOOGLE_CLIENT_SECRET": "s",
                           "KB_ALLOWED_DOMAINS": "@Example.com, other.org, @"}, dotenv=tmp_path / "none")
    assert s.auth_provider == "google" and s.allowed_domains == ["example.com", "other.org"]
    # a stray client id from another tool doesn't turn sign-in on
    assert Settings.load(env={"GOOGLE_CLIENT_ID": "g"}, dotenv=tmp_path / "none").auth_provider is None
    s = Settings.load(env={"GITHUB_CLIENT_ID": "x", "GITHUB_CLIENT_SECRET": "y", "KB_ALLOWED_GITHUB_USERS": "Alice"},
                      dotenv=tmp_path / "none")
    assert s.auth_provider == "github" and s.allowed_users == ["alice"]
    s = Settings.load(env={"KB_AUTH_PROVIDER": "Microsoft"}, dotenv=tmp_path / "none")
    assert s.auth_provider == "microsoft"
    assert Settings.load(env={}, dotenv=tmp_path / "none").auth_provider is None


def provider_settings(tmp_path, provider, **overrides):
    values = dict(data_dir=tmp_path, auth_provider=provider, base_url="https://kb.example.com",
                  allowed_domains=["example.com"], **new_keys_lower())
    values.update({f"{provider}_client_id": "id", f"{provider}_client_secret": "secret"})
    if provider == "microsoft":
        values["microsoft_tenant_id"] = TENANT
    values.update(overrides)
    return Settings(**values)


@pytest.mark.parametrize("provider, cls", [("google", "GoogleProvider"), ("microsoft", "AzureProvider")])
def test_sign_in_builds_google_and_microsoft_providers(tmp_path, provider, cls):
    overrides = {"microsoft_tenant_id": TENANT.upper()} if provider == "microsoft" else {}
    auth, middleware = build_auth(provider_settings(tmp_path, provider, **overrides))
    if provider == "microsoft":
        assert TENANT in auth._upstream_authorization_endpoint      # sent lower-case, like Entra's issuer
    assert type(auth).__name__ == cls and len(middleware) == 1


@pytest.mark.parametrize("provider, overrides", [
    ("microsoft", {"microsoft_tenant_id": "organizations"}),
    ("microsoft", {"microsoft_tenant_id": "example.onmicrosoft.com"}),
    ("microsoft", {"microsoft_tenant_id": None}),
    ("github", {"github_client_id": "id", "github_client_secret": "secret"}),   # domains with GitHub
    ("google", {"google_client_secret": None}),
    ("google", {"allowed_domains": []}),
    ("nope", {}),
])
def test_sign_in_refuses_unsafe_or_incomplete_setups(tmp_path, provider, overrides):
    values = dict(provider_settings(tmp_path, "google").__dict__) if provider == "nope" else None
    settings = (Settings(**{**values, "auth_provider": "nope"}) if values
                else provider_settings(tmp_path, provider, **overrides))
    with pytest.raises(AuthConfigError):
        build_auth(settings)
