from __future__ import annotations

import pytest

from src import gmail_client, server


def test_account_email_resolves_to_its_directory_or_the_default(monkeypatch, tmp_path) -> None:
    (tmp_path / "Second@Example.com").mkdir()
    monkeypatch.setattr(gmail_client, "ACCOUNTS_DIR", tmp_path)
    monkeypatch.setattr(gmail_client, "_default_email", "main@example.com")

    assert gmail_client.account_files(None) == (
        gmail_client.CREDENTIALS_FILE,
        gmail_client.TOKEN_FILE,
    )
    assert gmail_client.account_files("MAIN@example.com")[1] == gmail_client.TOKEN_FILE
    assert (
        gmail_client.account_files("second@example.com")[1]
        == tmp_path / "Second@Example.com" / "token.pickle"
    )
    with pytest.raises(ValueError, match="main@example.com, Second@Example.com"):
        gmail_client.account_files("../gmail_token")


def test_draft_made_on_an_account_is_sent_from_that_account(monkeypatch) -> None:
    accounts: list[str | None] = []
    monkeypatch.setattr(
        server.gmail_client,
        "authenticate",
        lambda account=None: accounts.append(account) or object(),
    )
    monkeypatch.setattr(server.gmail_client, "create_draft", lambda *args: {"id": "draft-1"})
    monkeypatch.setattr(server.gmail_client, "send_draft", lambda *args: {"id": "msg-1"})

    draft = server.gmail_create_draft(
        to="a@example.com",
        subject="Hi",
        body="Body",
        account="second@example.com",
    )
    sent = server.gmail_send_draft(**draft["next_actions"][0]["arguments"])

    assert sent.startswith("Draft sent successfully!")
    assert accounts == ["second@example.com", "second@example.com"]


def test_restore_acts_on_the_account_that_made_the_change(monkeypatch) -> None:
    accounts: list[str | None] = []
    monkeypatch.setattr(
        server.gmail_client,
        "authenticate",
        lambda account=None: accounts.append(account) or object(),
    )
    monkeypatch.setattr(server.gmail_client, "trash_message", lambda *args: {"labelIds": ["TRASH"]})
    monkeypatch.setattr(server.gmail_client, "untrash_message", lambda *args: {"labelIds": ["INBOX"]})

    trashed = server.gmail_delete_email("msg-1", account="second@example.com")
    restored = server.gmail_restore_email(trashed["restore_token"])

    assert restored["status"] == "ok"
    assert accounts == ["second@example.com", "second@example.com"]
