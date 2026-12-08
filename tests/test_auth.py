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


def github_settings(tmp_path, **overrides):
    values = dict(data_dir=tmp_path, github_client_id="id", github_client_secret="secret",
                  base_url="https://kb.example.com", allowed_github_users=["alice"], **new_keys_lower())
    values.update(overrides)
    return Settings(**values)


def new_keys_lower():
    keys = new_keys()
    return {"jwt_signing_key": keys["KB_JWT_SIGNING_KEY"], "storage_encryption_key": keys["KB_STORAGE_ENCRYPTION_KEY"]}


def test_sign_in_is_off_without_github_app(tmp_path):
    assert build_auth(Settings(data_dir=tmp_path)) == (None, [])


@pytest.mark.parametrize("missing", ["allowed_github_users", "base_url", "jwt_signing_key", "storage_encryption_key"])
def test_sign_in_refuses_half_configured(tmp_path, missing):
    empty = [] if missing == "allowed_github_users" else None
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
