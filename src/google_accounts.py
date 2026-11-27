"""One Google sign-in per account, shared by every Google MCP server on this machine.

Layout of ACCOUNTS_DIR (~/.config/google-accounts, or $GOOGLE_ACCOUNTS_DIR):
  credentials.json   OAuth desktop client used by `login`
  default            email of the account used when a tool names none
  <email>.json       that account's token (authorized-user JSON, mode 0600)

$GOOGLE_DEFAULT_ACCOUNT overrides the `default` file for one process.

Servers only read tokens. `python -m src.google_accounts login [email]` is the
single place a token is created or widened, always with LOGIN_SCOPES, so one
server can never narrow the scopes another relies on.

This file is kept identical in drive-mcp, gmail-mcp and gworkspace-mcp.
"""

import json
import os
import sys
from pathlib import Path

from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials

ACCOUNTS_DIR = Path(
    os.environ.get("GOOGLE_ACCOUNTS_DIR") or Path.home() / ".config" / "google-accounts"
).expanduser()
CLIENT_FILE = "credentials.json"
DEFAULT_FILE = "default"
LOGIN_COMMAND = "python -m src.google_accounts login"

_API = "https://www.googleapis.com/auth/"
LOGIN_SCOPES = [
    _API + "gmail.readonly",
    _API + "gmail.send",
    _API + "gmail.modify",
    _API + "gmail.labels",
    _API + "gmail.settings.basic",
    _API + "drive",
    _API + "documents",
    _API + "spreadsheets",
    _API + "calendar",
    _API + "contacts.readonly",
]

_cache: dict[str, Credentials] = {}


def accounts() -> list[str]:
    """Emails that have a token in ACCOUNTS_DIR."""
    return sorted(path.stem for path in ACCOUNTS_DIR.glob("*@*.json"))


def default_account() -> str:
    """Email used when a tool names no account."""
    configured = os.environ.get("GOOGLE_DEFAULT_ACCOUNT", "").strip()
    if configured:
        return configured
    path = ACCOUNTS_DIR / DEFAULT_FILE
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    raise RuntimeError(f"No default Google account. Run: {LOGIN_COMMAND} <email>")


def resolve(account: str | None) -> str:
    """Return the configured email for a requested account (default when omitted)."""
    wanted = (account or default_account()).strip()
    known = accounts()
    for email in known:
        if email.lower() == wanted.lower():
            return email
    raise ValueError(
        f"Unknown Google account '{wanted}'. Configured accounts: "
        f"{', '.join(known) or 'none'}. Add one with: {LOGIN_COMMAND} <email>"
    )


def list_accounts() -> list[dict]:
    """Configured accounts, marking the one used when a tool names none."""
    default = resolve(None)
    return [{"account": email, "default": email == default} for email in accounts()]


def token_scopes(account: str | None = None) -> list[str]:
    """Scopes granted to an account's token."""
    return list(_load(resolve(account)).scopes or [])


def credentials(account: str | None, scopes: list[str]) -> Credentials:
    """Return fresh credentials for an account, which must already hold `scopes`."""
    email = resolve(account)
    creds = _load(email)
    missing = [scope for scope in scopes if scope not in (creds.scopes or [])]
    if missing:
        raise PermissionError(
            f"The token for {email} lacks {', '.join(missing)}. "
            f"Re-authorize it with: {LOGIN_COMMAND} {email}"
        )
    if not creds.valid:
        creds.refresh(Request())
    return creds


def _load(email: str) -> Credentials:
    creds = _cache.get(email)
    if creds is None:
        creds = Credentials.from_authorized_user_file(str(ACCOUNTS_DIR / f"{email}.json"))
        _cache[email] = creds
    return creds


def login(email: str | None = None) -> str:
    """Run browser consent for an account and store its token; returns the email."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    expected = email or default_account()
    # Google reports granted scopes in its own order; compare them ourselves below.
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
    flow = InstalledAppFlow.from_client_secrets_file(
        str(ACCOUNTS_DIR / CLIENT_FILE), LOGIN_SCOPES
    )
    creds = flow.run_local_server(port=0, login_hint=expected, prompt="consent")

    granted = set(creds.granted_scopes or creds.scopes or [])
    missing = [scope for scope in LOGIN_SCOPES if scope not in granted]
    if missing:
        raise SystemExit(f"Not saved: consent left out {', '.join(missing)}")
    if not creds.refresh_token:
        raise SystemExit("Not saved: Google returned no refresh token")
    profile = AuthorizedSession(creds).get(
        "https://gmail.googleapis.com/gmail/v1/users/me/profile", timeout=30
    ).json()
    signed_in = profile.get("emailAddress", "")
    if signed_in.lower() != expected.lower():
        raise SystemExit(
            f"Not saved: signed in as {signed_in or 'unknown'}, expected {expected}"
        )

    _write_private(
        ACCOUNTS_DIR / f"{signed_in}.json",
        json.dumps(
            {
                "type": "authorized_user",
                "client_id": creds.client_id,
                "client_secret": creds.client_secret,
                "refresh_token": creds.refresh_token,
                "scopes": LOGIN_SCOPES,
            },
            indent=2,
        ),
    )
    if not (ACCOUNTS_DIR / DEFAULT_FILE).exists():
        _write_private(ACCOUNTS_DIR / DEFAULT_FILE, signed_in + "\n")
    _cache.pop(signed_in, None)
    return signed_in


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    staged = path.with_name(path.name + ".new")
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(staged, path)


def main(argv: list[str]) -> int:
    if argv[:1] == ["login"] and len(argv) <= 2:
        print(f"Saved token for {login(*argv[1:])}")
        return 0
    if argv == ["list"]:
        for entry in list_accounts():
            print(entry["account"] + (" (default)" if entry["default"] else ""))
        return 0
    print(f"usage: {LOGIN_COMMAND} [email] | python -m src.google_accounts list")
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
