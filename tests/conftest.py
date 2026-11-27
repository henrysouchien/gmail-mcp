"""Point every test at a throwaway two-account sign-in store, never the real one."""

import json

import pytest

from src import google_accounts

DEFAULT_ACCOUNT = "main@example.com"
OTHER_ACCOUNT = "second@example.com"


@pytest.fixture(autouse=True)
def fake_accounts(monkeypatch, tmp_path):
    store = tmp_path / "google-accounts"
    store.mkdir()
    monkeypatch.setattr(google_accounts, "ACCOUNTS_DIR", store)
    monkeypatch.setattr(google_accounts, "_cache", {})
    monkeypatch.delenv("GOOGLE_DEFAULT_ACCOUNT", raising=False)
    token = {
        "type": "authorized_user",
        "client_id": "client",
        "client_secret": "secret",
        "refresh_token": "refresh",
        "scopes": google_accounts.LOGIN_SCOPES,
    }
    for email in (DEFAULT_ACCOUNT, OTHER_ACCOUNT):
        (store / f"{email}.json").write_text(json.dumps(token), encoding="utf-8")
    (store / "default").write_text(DEFAULT_ACCOUNT + "\n", encoding="utf-8")
    return store
