import json

import pytest

from src import google_accounts


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(google_accounts, "ACCOUNTS_DIR", tmp_path)
    monkeypatch.setattr(google_accounts, "_cache", {})
    monkeypatch.delenv("GOOGLE_DEFAULT_ACCOUNT", raising=False)
    token = {
        "type": "authorized_user",
        "client_id": "client",
        "client_secret": "secret",
        "refresh_token": "refresh",
        "scopes": ["scope-a"],
    }
    for email in ("Main@Example.com", "second@example.com"):
        (tmp_path / f"{email}.json").write_text(json.dumps(token), encoding="utf-8")
    (tmp_path / "credentials.json").write_text("{}", encoding="utf-8")
    (tmp_path / "default").write_text("main@example.com\n", encoding="utf-8")
    return tmp_path


def test_accounts_resolve_by_email_and_fall_back_to_the_default(store, monkeypatch):
    assert google_accounts.resolve(None) == "Main@Example.com"
    assert google_accounts.resolve("SECOND@example.com") == "second@example.com"
    assert google_accounts.list_accounts() == [
        {"account": "Main@Example.com", "default": True},
        {"account": "second@example.com", "default": False},
    ]
    with pytest.raises(ValueError, match="Main@Example.com, second@example.com"):
        google_accounts.resolve("../credentials")

    monkeypatch.setenv("GOOGLE_DEFAULT_ACCOUNT", "second@example.com")
    assert google_accounts.resolve(None) == "second@example.com"


def test_token_without_a_required_scope_is_refused_with_the_login_command(store):
    with pytest.raises(PermissionError, match="login Main@Example.com"):
        google_accounts.credentials(None, ["scope-a", "scope-b"])
