"""Google sign-in for the Gmail and Drive sources: a user token saved once, or a service account."""

import os
from pathlib import Path


def _needs_extra(what: str):
    return RuntimeError(f"{what} needs the extra packages: pip install 'kb-mcp[google]'")


def user_credentials(token_path: Path, scopes: list[str], client_file: Path, *, interactive: bool,
                     sign_in_command: str, what: str):
    """Credentials from a saved user token, refreshed when expired. interactive: open a browser to sign in."""
    try:
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
    except ImportError:
        raise _needs_extra(what) from None

    creds = Credentials.from_authorized_user_file(str(token_path), scopes) if token_path.exists() else None
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            save_token(token_path, creds)
        except RefreshError:
            creds = None
    if not creds or not creds.valid:
        if not interactive:
            raise RuntimeError(f"{what} is not signed in (or the sign-in expired): run `{sign_in_command}`")
        if not client_file.exists():
            raise RuntimeError(f"put your Google OAuth client file (Desktop app) at {client_file} (see README)")
        from google_auth_oauthlib.flow import InstalledAppFlow

        creds = InstalledAppFlow.from_client_secrets_file(str(client_file), scopes).run_local_server(port=0)
        save_token(token_path, creds)
    return creds


def service_account_credentials(key_file: Path, scopes: list[str], what: str):
    try:
        from google.oauth2 import service_account
    except ImportError:
        raise _needs_extra(what) from None
    if not key_file.is_file():
        raise RuntimeError(f"service account key file not found: {key_file}")
    return service_account.Credentials.from_service_account_file(str(key_file), scopes=scopes)


def build(api: str, version: str, creds, what: str):
    try:
        from googleapiclient.discovery import build as _build
    except ImportError:
        raise _needs_extra(what) from None
    return _build(api, version, credentials=creds, cache_discovery=False)


def save_token(path: Path, creds) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(creds.to_json())
