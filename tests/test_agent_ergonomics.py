"""What a cold agent meets first: pasted links, search pages, previews, replies, refusals."""

from __future__ import annotations

import asyncio
import json

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from src import gmail_client, server

MAIN = "main@example.com"
OTHER = "second@example.com"
HEX_ID = "1a21e84615a17ce9"


@pytest.fixture
def mailboxes(monkeypatch):
    """Services are the mailbox email, so fakes can answer per mailbox."""
    monkeypatch.setattr(
        server.gmail_client,
        "authenticate",
        lambda account=None: server.google_accounts.resolve(account),
    )


def _message(**fields) -> dict:
    return {
        "id": HEX_ID,
        "threadId": "thread-1",
        "from": "sender@example.com",
        "to": MAIN,
        "cc": "",
        "subject": "Question",
        "date": "Fri, 27 Nov 2026 19:38:41 +0000",
        "labelIds": ["INBOX"],
        "message_id": "<m1@example.com>",
        "references": "",
        "reply_to": "",
        "body": "Hello",
        "snippet": "",
        **fields,
    }


def test_a_pasted_gmail_link_reads_the_message_it_ends_in(monkeypatch, mailboxes):
    read: list[tuple[str, str]] = []
    monkeypatch.setattr(
        server.gmail_client,
        "get_message",
        lambda service, message_id: read.append((service, message_id)) or _message(),
    )

    text = server.gmail_read_email(f"https://mail.google.com/mail/u/0/#inbox/{HEX_ID}")

    assert text.startswith(f"Account: {MAIN}\n")
    assert read == [(MAIN, HEX_ID)]


def test_a_link_into_the_other_mailbox_is_redirected_without_reading(monkeypatch, mailboxes):
    read: list[str] = []
    monkeypatch.setattr(server.gmail_client, "get_message", lambda service, message_id: read.append(service))

    result = server.gmail_read_email(f"https://mail.google.com/mail/u/{OTHER}/#all/{HEX_ID}")

    assert result["error_class"] == "InOtherAccount"
    assert result["suggested_tool_calls"] == [
        {"name": "gmail_read_email", "args": {"message_id": HEX_ID, "account": OTHER}}
    ]
    assert result["account"] == MAIN
    assert read == []


def test_a_web_token_is_not_a_message_id_and_reaches_no_api(monkeypatch, mailboxes):
    monkeypatch.setattr(
        server.gmail_client,
        "get_message",
        lambda *args: (_ for _ in ()).throw(AssertionError("no API call")),
    )

    result = server.gmail_read_email(
        "https://mail.google.com/mail/u/0/#inbox/FMfcgzQbfLzzzzzzzzzzzzzzzzzzzzzz", account=OTHER
    )

    assert result["error_class"] == "InvalidMessageId"
    assert "gmail_search_emails" in result["message"]
    assert result["suggested_tool_calls"] == [
        {"name": "gmail_list_inbox", "args": {"max_results": 20, "account": OTHER}}
    ]


def test_search_says_how_many_are_shown_and_when_more_match(monkeypatch, mailboxes):
    asked: list[int] = []

    def list_messages(service, max_results, query, page_info):
        asked.append(max_results)
        page_info["more"] = True
        return [_message(snippet="I&#39;m here\u034f \u200c\u034f \u200c")]

    monkeypatch.setattr(server.gmail_client, "list_messages", list_messages)

    text = server.gmail_search_emails("from:sender", max_results=500)

    lines = text.splitlines()
    assert lines[1] == "Search results for 'from:sender' (1 shown, newest first):"
    assert "max_results is capped at 100." in text
    assert "More messages match than are shown" in text
    assert "Preview: I'm here\n" in text
    assert asked == [100]


def test_max_results_below_one_is_refused_with_the_corrected_call():
    result = server.gmail_search_emails("invoice", max_results=0, account=OTHER)

    assert result["error_class"] == "InvalidMaxResults"
    assert result["suggested_tool_calls"] == [
        {"name": "gmail_search_emails", "args": {"query": "invoice", "max_results": 20, "account": OTHER}}
    ]


def test_follow_up_calls_name_the_mailbox_and_close_labels(monkeypatch, mailboxes):
    monkeypatch.setattr(server.gmail_client, "get_label_id", lambda service, name: None)
    monkeypatch.setattr(
        server.gmail_client,
        "get_labels",
        lambda service: [{"name": "Historical/Receipts"}, {"name": "People"}],
    )

    result = server.gmail_list_inbox(label="Receipt", account=OTHER)

    assert result["suggested_tool_calls"] == [{"name": "gmail_list_labels", "args": {"account": OTHER}}]
    assert result["names_correction"]["label"].startswith("Did you mean `Historical/Receipts`?")


def test_restore_acts_on_the_mailbox_of_the_change_even_after_the_default_moves(
    monkeypatch, fake_accounts
):
    used: list[str | None] = []
    monkeypatch.setattr(server.gmail_client, "authenticate", lambda account=None: used.append(account))
    monkeypatch.setattr(server.gmail_client, "trash_message", lambda *args: {"labelIds": ["TRASH"]})
    monkeypatch.setattr(server.gmail_client, "untrash_message", lambda *args: {"labelIds": ["INBOX"]})

    trashed = server.gmail_delete_email("msg-1")
    (fake_accounts / "default").write_text(OTHER + "\n", encoding="utf-8")
    restored = server.gmail_restore_email(trashed["restore_token"])

    assert restored["account"] == MAIN
    assert used == [None, MAIN]


def test_permanent_delete_is_refused_with_the_trash_call(monkeypatch):
    monkeypatch.setattr(
        server.gmail_client,
        "authenticate",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("no API call")),
    )

    result = server.gmail_delete_email(HEX_ID, permanent=True, account=OTHER)

    assert result["error_class"] == "PermanentDeleteUnavailable"
    assert result["suggested_tool_calls"] == [
        {"name": "gmail_delete_email", "args": {"message_id": HEX_ID, "permanent": False, "account": OTHER}}
    ]


@pytest.mark.parametrize(
    ("original", "reply_all", "to", "cc"),
    [
        (
            {"from": "Ann <ann@example.com>", "to": f"{MAIN}, bob@example.com", "cc": f"carl@example.com, {MAIN}"},
            True,
            "Ann <ann@example.com>, bob@example.com",
            "carl@example.com",
        ),
        (
            {"from": f"Me <{MAIN}>", "to": "julie@example.com", "cc": ""},
            False,
            "julie@example.com",
            None,
        ),
        (
            {"from": "list@example.com", "reply_to": "owner@example.com", "to": MAIN},
            False,
            "owner@example.com",
            None,
        ),
    ],
    ids=["reply-all-drops-own-address", "reply-to-own-sent-message", "reply-to-header"],
)
def test_reply_drafts_never_address_the_mailbox_itself(monkeypatch, original, reply_all, to, cc):
    made: list[dict] = []
    monkeypatch.setattr(server.gmail_client, "authenticate", lambda account=None: object())
    monkeypatch.setattr(server.gmail_client, "get_message", lambda svc, message_id: _message(**original))
    monkeypatch.setattr(server.gmail_client, "create_message", lambda **kwargs: made.append(kwargs) or {})
    monkeypatch.setattr(server.gmail_client, "create_draft", lambda svc, message: {"id": "draft-1"})

    result = server.gmail_create_reply_draft(HEX_ID, "Thanks", reply_all=reply_all)

    assert (made[0]["to"], made[0]["cc"]) == (to, cc)
    assert (result["to"], result["cc"]) == (to, cc or "")


def test_query_operators_passed_as_arguments_point_at_query():
    with pytest.raises(ToolError) as refused:
        asyncio.run(server.mcp.call_tool("gmail_search_emails", {"query": "invoice", "from": "amazon"}))
    with pytest.raises(ToolError) as renamed:
        asyncio.run(server.mcp.call_tool("gmail_search_contacts", {"name": "Ann"}))

    hint = json.loads(str(refused.value))
    assert 'query="from:amazon"' in hint["names_correction"]["from"]
    assert json.loads(str(renamed.value))["suggested_tool_calls"] == [
        {"name": "gmail_search_contacts", "args": {"query": "Ann"}}
    ]


def test_account_argument_names_the_signed_in_emails():
    tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}

    description = tools["gmail_search_emails"].inputSchema["properties"]["account"]["description"]

    assert description.startswith("Google account email; omit for the default.")


def test_bodies_lose_invisible_filler_and_blank_line_runs():
    assert gmail_client.tidy_body("Hi \u200c\r\n\r\n\r\n\n \nthere\u034f  ") == "Hi\n\nthere"
