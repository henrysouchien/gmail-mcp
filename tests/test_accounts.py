from __future__ import annotations

from src import server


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

    assert sent.startswith("Account: second@example.com\nDraft sent successfully!")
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
