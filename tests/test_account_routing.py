"""Every result names its mailbox; a miss points at the mailbox that has the item."""

from __future__ import annotations

import asyncio
import json

import pytest
from googleapiclient.errors import HttpError
from mcp.server.fastmcp.exceptions import ToolError

from src import gmail_client, server

MAIN = "main@example.com"
OTHER = "second@example.com"


class _Response:
    def __init__(self, status: int):
        self.status = status
        self.reason = "fake error"


def _not_found() -> HttpError:
    return HttpError(_Response(404), b"Requested entity was not found.")


class _Execute:
    def __init__(self, result):
        self.result = result

    def execute(self):
        return self.result


@pytest.fixture
def mailboxes(monkeypatch):
    """Services are the mailbox email, so fakes can answer per mailbox."""
    monkeypatch.setattr(
        server.gmail_client,
        "authenticate",
        lambda account=None: server.google_accounts.resolve(account),
    )


def _held_by(holder: str, calls: list | None = None):
    def lookup(service, item_id):
        if calls is not None:
            calls.append(service)
        if service != holder:
            raise _not_found()
        return {"id": item_id}

    return lookup


def test_message_in_the_other_mailbox_is_redirected_with_the_exact_call(monkeypatch, mailboxes):
    monkeypatch.setattr(server.gmail_client, "get_message", _held_by(OTHER))
    monkeypatch.setattr(server.gmail_client, "find_message", _held_by(OTHER))

    result = server.gmail_read_email("msg-9")

    assert result == {
        "status": "error",
        "error_class": "InOtherAccount",
        "message": f"Message msg-9 is not in {MAIN}; it is in {OTHER}.",
        "names_correction": {},
        "suggested_tool_calls": [
            {"name": "gmail_read_email", "args": {"message_id": "msg-9", "account": OTHER}}
        ],
        "account": MAIN,
    }


def test_missing_everywhere_keeps_the_error_and_never_acts_in_the_other_mailbox(monkeypatch, mailboxes):
    trashed: list[str] = []
    monkeypatch.setattr(server.gmail_client, "trash_message", _held_by("nobody", trashed))
    monkeypatch.setattr(server.gmail_client, "find_message", _held_by("nobody"))

    result = server.gmail_delete_email("msg-9")

    assert result["error_class"] == "HttpError"
    assert result["message"].endswith(f"Message msg-9 is not in {MAIN} or {OTHER}.")
    assert result["suggested_tool_calls"][0]["name"] == "gmail_list_inbox"
    assert trashed == [MAIN]


def test_only_a_not_found_answer_looks_in_the_other_mailbox(monkeypatch, mailboxes):
    probed: list[str] = []
    monkeypatch.setattr(
        server.gmail_client,
        "get_message",
        lambda service, message_id: (_ for _ in ()).throw(RuntimeError("quota exceeded")),
    )
    monkeypatch.setattr(server.gmail_client, "find_message", _held_by(OTHER, probed))

    result = server.gmail_read_email("msg-9")

    assert result["error_class"] == "RuntimeError"
    assert result["message"] == "quota exceeded"
    assert probed == []


def test_draft_and_filter_ids_are_redirected_too(monkeypatch, mailboxes):
    deleted: list[str] = []
    sent: list[str] = []
    monkeypatch.setattr(server.gmail_client, "send_draft", lambda service, draft_id: sent.append(service))
    monkeypatch.setattr(server.gmail_client, "get_draft_preview", _held_by(OTHER))
    monkeypatch.setattr(server.gmail_client, "get_draft", _held_by(OTHER))
    monkeypatch.setattr(server.gmail_client, "token_scopes", lambda account=None: [gmail_client.SETTINGS_SCOPE])
    monkeypatch.setattr(server.gmail_client, "get_filter", _held_by(OTHER))
    monkeypatch.setattr(server.gmail_client, "delete_filter", lambda service, filter_id: deleted.append(service))

    draft = server.gmail_send_draft("draft-1")
    found_filter = server.gmail_delete_filter("filter-1", dry_run=True)

    assert draft["error_class"] == "InOtherAccount"
    # The redirect lands on the preview in the other mailbox, never on a send.
    assert draft["suggested_tool_calls"] == [
        {"name": "gmail_send_draft", "args": {"draft_id": "draft-1", "account": OTHER}}
    ]
    assert sent == []
    assert found_filter["error_class"] == "InOtherAccount"
    assert found_filter["suggested_tool_calls"] == [
        {
            "name": "gmail_delete_filter",
            "args": {"filter_id": "filter-1", "dry_run": True, "account": OTHER},
        }
    ]
    assert deleted == []


def test_empty_search_gives_the_call_for_the_mailbox_that_has_hits(monkeypatch, mailboxes):
    monkeypatch.setattr(server.gmail_client, "list_messages", lambda service, **kwargs: [])
    monkeypatch.setattr(
        server.gmail_client,
        "count_messages",
        lambda service, query, max_results: 3 if service == OTHER else 0,
    )

    text = server.gmail_search_emails("invoice", max_results=5)

    assert text.splitlines()[:2] == [f"Account: {MAIN}", f"No messages in {MAIN} match: invoice"]
    assert (
        f"{OTHER} has 3 matching message(s). Search it with: "
        f'gmail_search_emails(query="invoice", max_results=5, account="{OTHER}")'
    ) in text


def test_empty_search_in_both_mailboxes_lists_next_steps(monkeypatch, mailboxes):
    monkeypatch.setattr(server.gmail_client, "list_messages", lambda service, **kwargs: [])
    monkeypatch.setattr(server.gmail_client, "count_messages", lambda *args: 0)

    text = server.gmail_search_emails("invoice", account=OTHER)

    assert text.startswith(f"Account: {OTHER}\nNo messages in {OTHER} match: invoice")
    assert f"Searched {OTHER} and {MAIN}: nothing matches." in text
    assert "in:anywhere" in text and "gmail_search_contacts" in text


def test_results_name_the_resolved_mailbox(monkeypatch, mailboxes):
    monkeypatch.setattr(server.gmail_client, "get_labels", lambda service: [])
    monkeypatch.setattr(server.gmail_client, "list_messages", lambda service, **kwargs: [])

    labels = server.gmail_list_labels(account="SECOND@example.com")
    inbox = server.gmail_list_inbox()

    assert labels.startswith(f"Account: {OTHER}\n")
    assert inbox == f"Account: {MAIN}\nNo messages found in 'INBOX' of {MAIN}."


def test_unknown_account_is_answered_with_the_call_for_each_account_it_may_mean():
    named = server.gmail_list_filters(account="personal")
    typo = server.gmail_search_emails("invoice", account="secnd@example.com")

    assert named["error_class"] == "UnknownAccount"
    assert "personal, work or all are not accepted" in named["message"]
    assert named["suggested_tool_calls"] == [
        {"name": "gmail_list_filters", "args": {"account": MAIN}},
        {"name": "gmail_list_filters", "args": {"account": OTHER}},
    ]
    assert "account" not in named
    assert typo["names_correction"] == {"account": f"Use `{OTHER}`."}
    assert typo["suggested_tool_calls"] == [
        {"name": "gmail_search_emails", "args": {"query": "invoice", "account": OTHER}}
    ]


class _People:
    def __init__(self, calls: list, found: list[dict]):
        self.calls = calls
        self.found = found

    def searchContacts(self, **kwargs):
        self.calls.append(("searchContacts", kwargs))
        hits = [{"person": person} for person in self.found] if kwargs["query"] else []
        return _Execute({"results": hits})

    def connections(self):
        return self

    def list(self, **kwargs):
        self.calls.append(("connections.list", kwargs))
        return _Execute({"connections": self.found})


@pytest.fixture
def people(monkeypatch):
    calls: list = []
    found = [
        {
            "names": [{"displayName": "Ann Lee"}],
            "emailAddresses": [{"value": "ann@example.com"}],
            "organizations": [{"name": "Acme"}],
        }
    ]
    resource = _People(calls, found)

    def credentials(account, scopes):
        assert scopes == [gmail_client.CONTACTS_SCOPE]
        return account

    monkeypatch.setattr(gmail_client.google_accounts, "credentials", credentials)
    monkeypatch.setattr(
        gmail_client,
        "build",
        lambda api, version, **kwargs: type("Service", (), {"people": lambda self: resource})(),
    )
    return calls, found


def test_contact_search_warms_the_index_then_searches(people):
    calls, _ = people

    result = server.gmail_search_contacts("ann", max_results=50, account=OTHER)

    assert result == {
        "status": "ok",
        "count": 1,
        "contacts": [
            {"name": "Ann Lee", "emails": ["ann@example.com"], "phones": [], "organization": "Acme"}
        ],
        "account": OTHER,
    }
    readmask = "names,emailAddresses,phoneNumbers,organizations"
    assert calls == [
        ("searchContacts", {"query": "", "readMask": readmask}),
        ("searchContacts", {"query": "ann", "readMask": readmask, "pageSize": 30}),
    ]


def test_contacts_without_a_query_are_the_most_recently_changed(people):
    calls, _ = people

    result = server.gmail_search_contacts(max_results=3)

    assert result["count"] == 1
    assert calls == [
        (
            "connections.list",
            {
                "resourceName": "people/me",
                "personFields": "names,emailAddresses,phoneNumbers,organizations",
                "pageSize": 3,
                "sortOrder": "LAST_MODIFIED_DESCENDING",
            },
        )
    ]


def test_empty_contact_search_names_the_call_for_the_other_account(people):
    _, found = people
    found.clear()

    result = server.gmail_search_contacts("zed")

    assert result["count"] == 0
    assert MAIN in result["message"]
    assert result["suggested_tool_calls"][0] == {
        "name": "gmail_search_contacts",
        "args": {"query": "zed", "max_results": 20, "account": OTHER},
    }


def test_mcp_refuses_a_guessed_argument_and_runs_declared_ones(monkeypatch, mailboxes):
    monkeypatch.setattr(server.gmail_client, "get_labels", lambda service: [])

    with pytest.raises(ToolError) as refused:
        asyncio.run(server.mcp.call_tool("gmail_read_email", {"id": "msg-1"}))
    ran = asyncio.run(server.mcp.call_tool("gmail_list_labels", {"account": OTHER}))

    error = json.loads(str(refused.value))
    assert error["error_class"] == "UnknownArgument"
    assert error["names_correction"] == {"id": "Use `message_id`."}
    assert f"Account: {OTHER}" in json.dumps(ran, default=str)
