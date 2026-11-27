"""
MCP Server for Gmail.
Provides tools for reading, sending, and managing emails, and for looking up
the account's Google contacts.
"""

import base64
import difflib
import functools
import hashlib
import html
import inspect
import json
import re
from dataclasses import dataclass
from email.utils import formataddr, getaddresses
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, unquote, urlsplit

from . import gmail_client, google_accounts
from .strict_tools import StrictFastMCP

_IN_QUERY = "gmail_search_emails takes Gmail search operators in `query`"

# Create the MCP server
mcp = StrictFastMCP(
    "gmail-mcp",
    instructions=(
        "Gmail and Google Contacts for every signed-in Google account. Use these "
        "gmail_* tools when a task needs the user's email; other Gmail "
        "connectors may reach only one account. "
        + gmail_client.google_accounts.describe_accounts()
        + " Pass `account` (an email) to pick one; the default is used otherwise. "
        "Every result names its account, and an ID that is in the other account "
        "is answered with the exact call to make. Look up people's addresses "
        "with gmail_search_contacts."
    ),
    synonyms={
        **dict.fromkeys(
            ("id", "email_id", "msg_id", "mail_id"),
            ("message_id", "draft_id", "filter_id"),
        ),
        "thread_id": ("message_id",),
        **dict.fromkeys(("q", "search", "term"), ("query",)),
        **dict.fromkeys(("name", "person", "who", "contact"), ("query",)),
        **dict.fromkeys(
            ("limit", "max", "count", "num_results", "page_size"), ("max_results",)
        ),
        **dict.fromkeys(("recipient", "recipients"), ("to",)),
        "to": ("to_address",),
        "to_address": ("to",),
        **dict.fromkeys(("message", "content", "text_body"), ("body",)),
        **dict.fromkeys(("folder", "label_name"), ("label",)),
        "label": ("add_labels",),
        "labels": ("add_labels", "label"),
        "unread": ("unread_only",),
        "text": ("query", "body"),
        "title": ("subject",),
        "draft": ("draft_id",),
        "filter": ("filter_id",),
        "token": ("confirm_token", "restore_token"),
        **dict.fromkeys(("from", "sender"), ("from_address",)),
        **dict.fromkeys(
            ("user", "email_account", "account_email", "mailbox"), ("account",)
        ),
    },
    hints={
        **dict.fromkeys(
            ("from", "sender"),
            f'{_IN_QUERY}, e.g. query="from:amazon". A draft is sent from the `account` mailbox.',
        ),
        "to": f'{_IN_QUERY}, e.g. query="to:bob@example.com".',
        "subject": f'{_IN_QUERY}, e.g. query="subject:invoice".',
        **dict.fromkeys(
            ("after", "before", "newer_than", "older_than", "since", "date"),
            f'{_IN_QUERY}, e.g. query="after:2026/11/01 before:2026/12/01" or query="newer_than:7d".',
        ),
        "label": (
            f'{_IN_QUERY}, e.g. query="label:Receipts"; gmail_list_inbox lists one label '
            "with `label`, and gmail_manage_labels changes labels with `add_labels`/`remove_labels`."
        ),
        **dict.fromkeys(
            ("unread", "is_unread"),
            f'{_IN_QUERY}, e.g. query="is:unread"; gmail_list_inbox takes unread_only=true.',
        ),
        "has_attachment": f'{_IN_QUERY}, e.g. query="has:attachment".',
        "query": "This tool takes no query. To search mail, call gmail_search_emails with `query`.",
        **dict.fromkeys(
            ("dry_run", "preview"),
            "Only gmail_delete_filter takes dry_run. gmail_send_draft without confirm_token "
            "returns a preview of the draft and sends nothing; gmail_create_draft never sends; "
            "trash and label changes return a restore_token for gmail_restore_email.",
        ),
    },
    argument_descriptions={"account": google_accounts.account_argument()},
)


@dataclass
class ToolError:
    error_class: str
    message: str
    names_correction: dict[str, Any] | None = None
    suggested_tool_calls: list[dict[str, Any]] | None = None

    def to_envelope(self) -> dict[str, Any]:
        return {
            "status": "error",
            "error_class": self.error_class,
            "message": self.message,
            "names_correction": self.names_correction or {},
            "suggested_tool_calls": self.suggested_tool_calls or [],
        }


def _exception_envelope(
    exc: Exception,
    *,
    error_class: str | None = None,
    suggested_tool_calls: list[dict[str, Any]] | None = None,
    names_correction: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return ToolError(
        error_class=error_class or type(exc).__name__,
        message=str(exc),
        names_correction=names_correction,
        suggested_tool_calls=suggested_tool_calls,
    ).to_envelope()


def _close_labels(label_name: str, names: list[str]) -> list[str]:
    """Up to three label names a mistyped or partial label name probably meant."""
    wanted = label_name.strip().lower()
    if not wanted:
        return []
    by_lower = {name.lower(): name for name in names}
    leaves = {name.rsplit("/", 1)[-1].lower(): name for name in names}
    matches = [name for name in names if wanted in name.lower()]
    matches += [by_lower[key] for key in difflib.get_close_matches(wanted, by_lower, n=3, cutoff=0.6)]
    matches += [leaves[key] for key in difflib.get_close_matches(wanted, leaves, n=3, cutoff=0.6)]
    return list(dict.fromkeys(matches))[:3]


def _label_not_found(label_name: str, service: Any = None) -> dict[str, Any]:
    correction = "Run gmail_list_labels and use one of the returned names."
    names: list[str] = []
    if service is not None:
        try:
            names = [label["name"] for label in gmail_client.get_labels(service)]
        except Exception:
            names = []
    close = _close_labels(label_name, names)
    if close:
        correction = f"Did you mean {' or '.join(f'`{name}`' for name in close)}? {correction}"
    return ToolError(
        error_class="LabelNotFound",
        message=f"Label not found: {label_name}",
        names_correction={"label": correction},
        suggested_tool_calls=[{"name": "gmail_list_labels", "args": {}}],
    ).to_envelope()


_SETTINGS_SCOPE = gmail_client.SETTINGS_SCOPE


def _reauth_required_envelope(account: str | None = None) -> dict[str, Any]:
    login = f"{gmail_client.google_accounts.LOGIN_COMMAND} {account or ''}".strip()
    return ToolError(
        error_class="ReauthRequired",
        message=(
            f"Filter management requires the {_SETTINGS_SCOPE} OAuth scope, which the current "
            f"token lacks. Re-authorize the account from the gmail-mcp checkout: {login}"
        ),
        suggested_tool_calls=[],
    ).to_envelope()


def _settings_scope_ok(account: str | None = None) -> bool:
    return _SETTINGS_SCOPE in gmail_client.token_scopes(account)


def _filter_exception_envelope(exc: Exception, account: str | None = None) -> dict[str, Any]:
    content = getattr(exc, "content", None)
    text = ""
    if content:
        text = (
            content.decode("utf-8", "replace")
            if isinstance(content, bytes)
            else str(content)
        )
    text = (text + " " + str(exc)).lower()
    if (
        ("insufficient" in text and "scope" in text)
        or "access_token_scope_insufficient" in text
        or "insufficientpermissions" in text
    ):
        return _reauth_required_envelope(account)
    return _exception_envelope(exc)


def _bulk_result(action: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    failed = sum(1 for item in results if item.get("status") == "error")
    succeeded = len(results) - failed
    return {
        "status": "ok" if failed == 0 else "partial_error",
        "action": action,
        "total": len(results),
        "succeeded": succeeded,
        "failed": failed,
        "results": results,
    }


def _draft_confirm_token(draft_id: str) -> str:
    digest = hashlib.sha256(f"gmail-send-draft:{draft_id}".encode("utf-8")).hexdigest()
    return f"gmail:{digest[:16]}"


def _draft_send_confirmation(draft_id: str) -> dict[str, Any]:
    """The send call to repeat; the account is pinned by _states_account."""
    confirm_token = _draft_confirm_token(draft_id)
    return {
        "status": "confirmation_required",
        "draft_id": draft_id,
        "confirm_token": confirm_token,
        "next_actions": [
            {
                "tool": "gmail_send_draft",
                "arguments": {"draft_id": draft_id, "confirm_token": confirm_token},
                "reason": "Send this draft after reviewing it.",
            }
        ],
    }


def _bulk_error(item: dict[str, Any], result: Any, *, error_class: str | None = None) -> dict[str, Any]:
    message = result.get("message") if isinstance(result, dict) else str(result)
    return {
        "status": "error",
        "item": item,
        "error_class": error_class or (result.get("error_class") if isinstance(result, dict) else "ToolError"),
        "message": message,
        "error_payload": result,
    }


def _bulk_dict_item(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {"value": value}


def _message_discovery_hint() -> list[dict[str, Any]]:
    return [{"name": "gmail_list_inbox", "args": {"max_results": 20}}]


_HEX_ID = re.compile(r"^[0-9a-fA-F]{10,24}$")


def _parse_message_ref(value: str) -> tuple[str | None, str | None]:
    """Return (API message ID, mailbox named by a link) for what was passed as message_id.

    A bare ID passes through. A mail.google.com link yields the hex ID at the
    end of its #fragment (or its th= / permmsgid=msg-f: parameter) and the
    mailbox email in /mail/u/<email>/. The ID is None when the value cannot be
    a Gmail API ID, such as the FMfcg… tokens of newer web links.
    """
    text = value.strip()
    if "mail.google.com" in text:
        parts = urlsplit(text if "://" in text else f"https://{text}")
        user = re.search(r"/u/([^/]+)", parts.path)
        mailbox = unquote(user.group(1)) if user and "@" in unquote(user.group(1)) else None
        params = parse_qs(parts.query)
        candidates = [segment for segment in unquote(parts.fragment).split("/") if segment][-1:]
        candidates += params.get("th", [])
        for permanent in params.get("permmsgid", []):
            number = permanent.removeprefix("msg-f:")
            if number.isdigit():
                candidates.append(format(int(number), "x"))
        found = next((c.split("?")[0] for c in candidates if _HEX_ID.match(c.split("?")[0])), None)
        return found, mailbox
    if not text or text.startswith("FMfcg") or re.search(r"[\s/<>@#?]", text):
        return None, None
    return text, None


def _invalid_message_id(value: str) -> dict[str, Any]:
    calls = _message_discovery_hint()
    header_id = value.strip().strip("<>")
    if re.fullmatch(r"[^\s<>@]+@[^\s<>@]+", header_id):
        calls.insert(0, {"name": "gmail_search_emails", "args": {"query": f"rfc822msgid:{header_id}"}})
    return ToolError(
        error_class="InvalidMessageId",
        message=(
            f"'{value}' is not a Gmail message ID. Message IDs are the `ID:` values that "
            "gmail_search_emails and gmail_list_inbox print (hex, e.g. 1a21e84615a17ce9); a "
            "mail.google.com link ending in such an ID is accepted too. Newer web links "
            "(…#inbox/FMfcg…) carry no API ID: find the message with gmail_search_emails "
            "(from:, subject:, after:)."
        ),
        names_correction={
            "message_id": "Use an ID: value from gmail_search_emails or gmail_list_inbox."
        },
        suggested_tool_calls=calls,
    ).to_envelope()


def _message_ref(
    value: str, *, tool: str, args: dict[str, Any], account: str | None
) -> tuple[str, dict[str, Any] | None]:
    """The API ID to use for `value`, or the error to return instead of calling Gmail.

    A link into the other signed-in mailbox is answered with InOtherAccount and
    the exact call there; the tool never acts in a mailbox it was not given.
    """
    message_id, mailbox = _parse_message_ref(value)
    if message_id is None:
        return value, _invalid_message_id(value)
    if mailbox:
        chosen = google_accounts.resolve(account)
        try:
            owner = google_accounts.resolve(mailbox)
        except google_accounts.UnknownAccount:
            owner = chosen
        if owner != chosen:
            return message_id, {
                **ToolError(
                    error_class="InOtherAccount",
                    message=f"The link is to a message in {owner}; this call used {chosen}.",
                    suggested_tool_calls=[
                        {"name": tool, "args": {**args, "message_id": message_id, "account": owner}}
                    ],
                ).to_envelope(),
                "account": chosen,
            }
    return message_id, None


def _make_restore_token(payload: dict[str, Any]) -> str:
    token_payload = {"version": 1, **payload}
    raw = json.dumps(token_payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _parse_restore_token(restore_token: str) -> dict[str, Any]:
    try:
        raw = base64.urlsafe_b64decode(restore_token.encode("ascii"))
        payload = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError("Invalid restore_token") from exc
    if not isinstance(payload, dict) or payload.get("version") != 1:
        raise ValueError("Invalid restore_token")
    return payload


def _unknown_account_envelope(
    tool: str, arguments: dict[str, Any], exc: google_accounts.UnknownAccount
) -> dict[str, Any]:
    """The same call once per account the caller may have meant; nothing runs."""
    if len(exc.suggestions) == 1:
        correction = f"Use `{exc.suggestions[0]}`."
    else:
        correction = f"Pass one of: {', '.join(exc.suggestions)}."
    return ToolError(
        error_class="UnknownAccount",
        message=str(exc),
        names_correction={"account": correction},
        suggested_tool_calls=[
            {"name": tool, "args": {**arguments, "account": email}} for email in exc.suggestions
        ],
    ).to_envelope()


def _pin_account(tool: str | None, arguments: dict[str, Any], email: str) -> None:
    """Name the mailbox in a follow-up call to a tool that takes `account`."""
    registered = mcp._tool_manager.get_tool(tool) if tool else None
    if registered and "account" in registered.parameters.get("properties", {}):
        arguments.setdefault("account", email)


def _states_account(tool: Callable[..., Any]) -> Callable[..., Any]:
    """Make every result of an account-scoped tool name the mailbox it came from.

    The account is resolved before the tool runs: an unknown one is answered
    with UnknownAccount and the same call for each account it may mean. Dict
    results gain a top-level "account", and every follow-up call they carry
    (suggested_tool_calls, next_actions) names that mailbox; text results start
    with "Account: <email>".
    """
    signature = inspect.signature(tool)

    @functools.wraps(tool)
    def stamped(*args: Any, **kwargs: Any) -> Any:
        arguments = dict(signature.bind(*args, **kwargs).arguments)
        try:
            email = google_accounts.resolve(arguments.get("account"))
        except google_accounts.UnknownAccount as exc:
            return _unknown_account_envelope(tool.__name__, arguments, exc)
        except RuntimeError:
            return tool(*args, **kwargs)
        result = tool(*args, **kwargs)
        if isinstance(result, dict):
            result.setdefault("account", email)
            for call in result.get("suggested_tool_calls") or []:
                if isinstance(call, dict):
                    _pin_account(call.get("name"), call.setdefault("args", {}), email)
            for action in result.get("next_actions") or []:
                if isinstance(action, dict):
                    _pin_account(action.get("tool"), action.setdefault("arguments", {}), email)
        elif isinstance(result, str):
            result = f"Account: {email}\n{result}"
        return result

    return stamped


def _call_text(tool: str, args: dict[str, Any]) -> str:
    """A tool call written out for an agent to repeat verbatim."""
    rendered = ", ".join(f"{key}={json.dumps(value)}" for key, value in args.items())
    return f"{tool}({rendered})"


def _is_not_found(exc: Exception) -> bool:
    return getattr(getattr(exc, "resp", None), "status", None) == 404


def _is_invalid_id(exc: Exception) -> bool:
    """Gmail's 400 for an ID that cannot exist, as opposed to one it does not hold."""
    if getattr(getattr(exc, "resp", None), "status", None) != 400:
        return False
    content = getattr(exc, "content", b"")
    text = content.decode("utf-8", "replace") if isinstance(content, bytes) else str(content)
    return "invalid id" in f"{text} {exc}".lower()


def _unless_elsewhere(
    exc: Exception,
    envelope: dict[str, Any],
    *,
    what: str,
    tool: str,
    args: dict[str, Any],
    account: str | None,
    probe: Callable[[Any], Any],
    invalid: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Redirect an ID Gmail does not know in the chosen mailbox to the one holding it.

    Only a 404 triggers the read-only `probe` in the other mailboxes. When one of
    them holds the item, the reply is an InOtherAccount error with the call to
    repeat there; otherwise `envelope` is returned, naming the mailboxes checked.
    A 400 "Invalid id" is answered with `invalid` when given.
    """
    if invalid is not None and _is_invalid_id(exc):
        return invalid
    if not _is_not_found(exc):
        return envelope
    chosen = google_accounts.resolve(account)
    checked = [chosen]
    unchecked = []
    for other in google_accounts.other_accounts(chosen):
        try:
            probe(gmail_client.authenticate(other))
        except Exception as probe_error:
            if _is_not_found(probe_error):
                checked.append(other)
            else:
                unchecked.append(f"{other} could not be checked: {probe_error}")
            continue
        return {
            **ToolError(
                error_class="InOtherAccount",
                message=f"{what} is not in {chosen}; it is in {other}.",
                suggested_tool_calls=[{"name": tool, "args": {**args, "account": other}}],
            ).to_envelope(),
            "account": chosen,
        }
    envelope["message"] = " ".join(
        [envelope["message"], f"{what} is not in {' or '.join(checked)}.", *unchecked]
    )
    return envelope


_MAX_RESULTS_CAP = 100


def _preview(snippet: str, limit: int = 100) -> str:
    """A message snippet as plain text: entities decoded, filler characters dropped."""
    text = " ".join(gmail_client.INVISIBLE_CHARS.sub("", html.unescape(snippet or "")).split())
    return text if len(text) <= limit else text[:limit].rstrip() + "..."


def _message_listing(heading: str, messages: list[dict], *, more: bool, capped: bool) -> str:
    """Text for a page of messages, newest first, with a note when more match."""
    lines = [f"{heading} ({len(messages)} shown, newest first):"]
    if capped:
        lines.append(f"max_results is capped at {_MAX_RESULTS_CAP}.")
    if more:
        lines.append(
            "More messages match than are shown: narrow the query (from:, after:, before:) "
            f"or raise max_results (up to {_MAX_RESULTS_CAP})."
        )
    lines.append("")
    for msg in messages:
        unread_marker = "[UNREAD] " if "UNREAD" in msg.get("labelIds", []) else ""
        lines += [
            f"{unread_marker}From: {msg['from']}",
            f"Subject: {msg['subject']}",
            f"Date: {msg['date']}",
            f"ID: {msg['id']}",
            f"Preview: {_preview(msg['snippet'])}",
            "-" * 50,
        ]
    return "\n".join(lines) + "\n"


def _max_results_error(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    return ToolError(
        error_class="InvalidMaxResults",
        message=f"max_results must be from 1 to {_MAX_RESULTS_CAP}; got {args.get('max_results')}.",
        names_correction={"max_results": f"Use a number from 1 to {_MAX_RESULTS_CAP}."},
        suggested_tool_calls=[{"name": tool, "args": {**args, "max_results": 20}}],
    ).to_envelope()


def _empty_search_reply(query: str, max_results: int, account: str | None) -> str:
    """Text for a search with no hits: where else the query matches, or what to try next."""
    chosen = google_accounts.resolve(account)
    lines = [f"No messages in {chosen} match: {query}"]
    searched = [chosen]
    for other in google_accounts.other_accounts(chosen):
        try:
            hits = gmail_client.count_messages(
                gmail_client.authenticate(other), query, max_results
            )
        except Exception as e:
            lines.append(f"{other} could not be searched: {e}")
            continue
        if hits:
            count = f"at least {hits}" if hits >= max_results else str(hits)
            call = _call_text(
                "gmail_search_emails",
                {"query": query, "max_results": max_results, "account": other},
            )
            lines.append(f"{other} has {count} matching message(s). Search it with: {call}")
            return "\n".join(lines)
        searched.append(other)
    lines += [
        f"Searched {' and '.join(searched)}: nothing matches. Next steps:",
        "- Broaden the query: fewer words, part of the subject, or wider after:/before: dates.",
        "- Add in:anywhere to include Spam and Trash.",
        "- Find a person's address with gmail_search_contacts, then search from:<address>.",
        "- Browse recent mail with gmail_list_inbox, or a folder named by gmail_list_labels.",
    ]
    return "\n".join(lines)


@mcp.tool()
def gmail_list_accounts() -> dict:
    """
    List the Gmail accounts this server can act on.

    Every gmail_* tool takes an optional `account` email; the account marked
    default is used when it is omitted. No need to call this first: the
    `account` argument of every tool already names the signed-in emails.

    Sibling tools: gmail_list_labels and gmail_list_inbox list the contents of
    one account's mailbox.
    """
    try:
        return {"status": "ok", "accounts": gmail_client.list_accounts()}
    except Exception as e:
        return _exception_envelope(e)


@mcp.tool()
@_states_account
def gmail_list_labels(account: str | None = None) -> str | dict:
    """
    List all Gmail labels (folders) in the mailbox.
    Returns both system labels (INBOX, SENT, etc.) and user-created labels.

    Args:
        account: Mailbox email (the signed-in emails are named in this argument's schema); default account when omitted

    Sibling tools: use gmail_list_inbox to list messages from a discovered
    label, and gmail_manage_labels/gmail_manage_labels_bulk to change labels.
    """
    try:
        service = gmail_client.authenticate(account)
        labels = gmail_client.get_labels(service)

        if not labels:
            return "No labels found."

        system_labels = []
        user_labels = []

        for label in labels:
            label_type = label.get('type', 'user')
            if label_type == 'system':
                system_labels.append(label['name'])
            else:
                user_labels.append(label['name'])

        result = "Gmail Labels:\n\n"

        if system_labels:
            result += "System Labels:\n"
            for name in sorted(system_labels):
                result += f"  - {name}\n"

        if user_labels:
            result += "\nUser Labels:\n"
            for name in sorted(user_labels):
                result += f"  - {name}\n"

        return result
    except Exception as e:
        return _exception_envelope(e, suggested_tool_calls=[])


@mcp.tool()
@_states_account
def gmail_list_inbox(
    max_results: int = 20,
    label: Optional[str] = None,
    unread_only: bool = False,
    account: str | None = None,
) -> str | dict:
    """
    List recent messages from inbox or a specific label, newest first.

    Args:
        max_results: Maximum number of messages to return, 1 to 100 (default: 20)
        label: Label/folder to list from (default: INBOX). Examples: "INBOX", "SENT", "STARRED", or custom labels
        unread_only: If True, only show unread messages
        account: Mailbox email (the signed-in emails are named in this argument's schema); default account when omitted

    Discovery: use gmail_list_labels to find valid label names before passing
    a custom label.

    Sibling tools: use gmail_read_email with a returned ID to inspect a
    message, or gmail_search_emails when label browsing is too broad.
    """
    if max_results < 1:
        return _max_results_error(
            "gmail_list_inbox",
            {"max_results": max_results, "label": label, "unread_only": unread_only},
        )
    try:
        service = gmail_client.authenticate(account)

        # Resolve label to ID
        label_name = label or 'INBOX'
        label_id = gmail_client.get_label_id(service, label_name)
        if not label_id:
            return _label_not_found(label_name, service)

        label_ids = [label_id]
        if unread_only:
            label_ids.append('UNREAD')

        page: dict[str, Any] = {}
        messages = gmail_client.list_messages(
            service,
            max_results=min(max_results, _MAX_RESULTS_CAP),
            label_ids=label_ids,
            page_info=page,
        )

        if not messages:
            return f"No messages found in '{label_name}' of {google_accounts.resolve(account)}."

        return _message_listing(
            f"Messages in '{label_name}'",
            messages,
            more=bool(page.get("more")),
            capped=max_results > _MAX_RESULTS_CAP,
        )
    except Exception as e:
        return _exception_envelope(e, suggested_tool_calls=[{"name": "gmail_list_labels", "args": {}}])


@mcp.tool()
@_states_account
def gmail_search_emails(
    query: str,
    max_results: int = 20,
    account: str | None = None,
) -> str | dict:
    """
    Search emails using Gmail query syntax. Results are newest first; each
    shows From, Subject, Date, ID and a preview.

    Args:
        query: Gmail search query. Examples:
            - "from:someone@example.com"
            - "subject:meeting"
            - "is:unread"
            - "has:attachment"
            - "after:2024/01/01"
            - "label:work"
            - "in:sent"
            - Combine: "from:boss@company.com is:unread after:2024/01/01"
        max_results: Maximum number of results to return, 1 to 100 (default: 20)
        account: Mailbox email (the signed-in emails are named in this argument's schema); default account when omitted

    Sender, dates, labels and the like are operators inside `query`, not
    separate arguments. When more messages match than are shown, the reply says so.

    Sibling tools: gmail_search_contacts looks up people's addresses to use in
    a from: or to: query; gmail_read_email opens a returned ID.
    """
    if max_results < 1:
        return _max_results_error("gmail_search_emails", {"query": query, "max_results": max_results})
    try:
        service = gmail_client.authenticate(account)

        page: dict[str, Any] = {}
        messages = gmail_client.list_messages(
            service,
            max_results=min(max_results, _MAX_RESULTS_CAP),
            query=query,
            page_info=page,
        )

        if not messages:
            return _empty_search_reply(query, min(max_results, _MAX_RESULTS_CAP), account)

        return _message_listing(
            f"Search results for '{query}'",
            messages,
            more=bool(page.get("more")),
            capped=max_results > _MAX_RESULTS_CAP,
        )
    except Exception as e:
        return _exception_envelope(e, suggested_tool_calls=[])


@mcp.tool()
@_states_account
def gmail_search_contacts(
    query: str | None = None,
    max_results: int = 20,
    account: str | None = None,
) -> dict:
    """
    Search the account's saved Google contacts by name, email or phone prefix.

    Args:
        query: Text to match against names, email addresses and phone numbers; omit to list the most recently changed contacts
        max_results: Maximum number of contacts to return (default: 20; a search returns at most 30)
        account: Google account email whose contacts to search (the signed-in emails are named in this argument's schema); default account when omitted

    Each contact has name, emails, phones and organization. Pass an email to
    gmail_create_draft as `to`, or to gmail_search_emails as from:<email>.

    Sibling tools: gmail_search_emails searches messages, not contacts.
    """
    try:
        contacts = gmail_client.search_contacts(account, query, max_results)
        result: dict[str, Any] = {"status": "ok", "count": len(contacts), "contacts": contacts}
        if not contacts and query:
            chosen = google_accounts.resolve(account)
            others = google_accounts.other_accounts(chosen)
            sender = f'"{query.strip()}"' if " " in query.strip() else query.strip()
            result["message"] = (
                f"No contacts in {chosen} match '{query}'. Try the other account, "
                f"a shorter prefix, or gmail_search_emails with from:{sender}."
            )
            result["suggested_tool_calls"] = [
                {
                    "name": "gmail_search_contacts",
                    "args": {"query": query, "max_results": max_results, "account": other},
                }
                for other in others
            ] + [{"name": "gmail_search_emails", "args": {"query": f"from:{sender}"}}]
        return result
    except Exception as e:
        return _exception_envelope(e, suggested_tool_calls=[])


@mcp.tool()
@_states_account
def gmail_read_email(message_id: str, account: str | None = None) -> str | dict:
    """
    Read the full content of an email by its message ID.

    Args:
        message_id: The ID of the message to read (the `ID:` in list or search results); a mail.google.com link ending in that ID is accepted
        account: Mailbox email (the signed-in emails are named in this argument's schema); default account when omitted

    Discovery: use gmail_list_inbox or gmail_search_emails first and pass the
    returned ID as message_id.
    """
    message_id, refused = _message_ref(message_id, tool="gmail_read_email", args={}, account=account)
    if refused:
        return refused
    try:
        service = gmail_client.authenticate(account)
        msg = gmail_client.get_message(service, message_id)

        result = "=" * 60 + "\n"
        result += f"From: {msg['from']}\n"
        result += f"To: {msg['to']}\n"
        if msg['cc']:
            result += f"Cc: {msg['cc']}\n"
        result += f"Subject: {msg['subject']}\n"
        result += f"Date: {msg['date']}\n"
        result += f"Labels: {', '.join(msg['labelIds'])}\n"
        result += f"Thread ID: {msg['threadId']}\n"
        result += f"Message ID: {msg['message_id']}\n"
        result += "=" * 60 + "\n\n"
        result += msg['body']

        return result
    except Exception as e:
        return _unless_elsewhere(
            e,
            _exception_envelope(e, suggested_tool_calls=_message_discovery_hint()),
            what=f"Message {message_id}",
            tool="gmail_read_email",
            args={"message_id": message_id},
            account=account,
            probe=lambda service: gmail_client.find_message(service, message_id),
            invalid=_invalid_message_id(message_id),
        )


@mcp.tool()
@_states_account
def gmail_create_draft(
    to: str,
    subject: str,
    body: str,
    cc: Optional[str] = None,
    bcc: Optional[str] = None,
    account: str | None = None,
) -> str | dict:
    """
    Compose a new email draft without sending it.

    Discovery: run `gmail_list_inbox` first to obtain `to` values, or
    `gmail_search_contacts` to look up a person's address.

    Args:
        to: Recipient email address(es), comma-separated for multiple
        subject: Email subject line
        body: Email body text (plain text)
        cc: CC recipients, comma-separated (optional)
        bcc: BCC recipients, comma-separated (optional)
        account: Mailbox email to draft from (the signed-in emails are named in this argument's schema); default account when omitted

    Use this for: starting a new email conversation safely as a draft.
    NOT for: sending an already-created draft -> see `gmail_send_draft`.
    NOT for: replying in an existing thread with a message ID -> see `gmail_create_reply_draft`.
    NOT for: finding messages or message IDs before acting → see `gmail_search_emails`.
    NOT for: reading existing email content without sending → see `gmail_read_email`.
    """
    try:
        service = gmail_client.authenticate(account)
        message = gmail_client.create_message(
            to=to,
            subject=subject,
            body=body,
            cc=cc,
            bcc=bcc
        )
        draft = gmail_client.create_draft(service, message)
        confirmation = _draft_send_confirmation(draft["id"])
        return {
            "status": "draft_created",
            "draft_id": draft["id"],
            "message": "Email draft created. Review it, then call gmail_send_draft with confirm_token to send.",
            "confirm_token": confirmation["confirm_token"],
            "next_actions": confirmation["next_actions"],
        }
    except Exception as e:
        return _exception_envelope(e, suggested_tool_calls=[{"name": "gmail_create_draft", "args": {"to": to, "subject": subject, "body": body}}])


@mcp.tool()
@_states_account
def gmail_send_draft(
    draft_id: str,
    confirm_token: str | None = None,
    account: str | None = None,
) -> str | dict:
    """
    Send an existing Gmail draft by draft ID, or preview it.

    Called without confirm_token (or with a wrong one) it sends nothing: it
    returns the draft's account, recipients, subject and the start of its body,
    with the exact send call in next_actions.

    Discovery: create or identify a draft first with `gmail_create_draft` or `gmail_create_reply_draft`;
    those tools return the draft_id and the `confirm_token`.

    Args:
        draft_id: Gmail draft ID to send
        confirm_token: Confirmation token returned by `gmail_create_draft`, `gmail_create_reply_draft` or a preview from this tool
        account: Mailbox email that holds the draft (the signed-in emails are named in this argument's schema); default account when omitted

    Use this for: the final irreversible send step after draft review.
    NOT for: composing new message content -> see `gmail_create_draft`.
    NOT for: composing a reply draft -> see `gmail_create_reply_draft`.
    """
    try:
        service = gmail_client.authenticate(account)
        if confirm_token != _draft_confirm_token(draft_id):
            preview = gmail_client.get_draft_preview(service, draft_id)
            confirmation = _draft_send_confirmation(draft_id)
            wrong = "confirm_token does not match this draft. " if confirm_token else ""
            return {
                "status": confirmation["status"],
                "draft_id": draft_id,
                "confirm_token": confirmation["confirm_token"],
                "preview": preview,
                "message": (
                    f"{wrong}Nothing was sent. Check the preview; to send it, make the call in next_actions."
                ),
                "next_actions": confirmation["next_actions"],
            }

        result = gmail_client.send_draft(service, draft_id)
        return f"Draft sent successfully!\nMessage ID: {result['id']}\nThread ID: {result.get('threadId', '')}"
    except Exception as e:
        correction = {"draft_id": "Use the draft_id returned by gmail_create_draft or gmail_create_reply_draft."}
        if _is_not_found(e):
            envelope = ToolError(
                error_class="DraftNotFound",
                message=f"Draft not found: {draft_id}.",
                names_correction=correction,
            ).to_envelope()
        else:
            envelope = _exception_envelope(e, names_correction=correction, suggested_tool_calls=[])
        # The redirect never carries the token: it lands on the preview in the other mailbox.
        return _unless_elsewhere(
            e,
            envelope,
            what=f"Draft {draft_id}",
            tool="gmail_send_draft",
            args={"draft_id": draft_id},
            account=account,
            probe=lambda service: gmail_client.get_draft(service, draft_id),
            invalid=ToolError(
                error_class="InvalidDraftId",
                message=f"'{draft_id}' is not a Gmail draft ID.",
                names_correction=correction,
            ).to_envelope(),
        )


def _reply_recipients(original: dict[str, Any], me: str, reply_all: bool) -> tuple[str, str | None]:
    """To and Cc for a reply; the replying mailbox is never among them.

    A reply to a message the mailbox itself sent goes to that message's
    recipients, as Gmail does; any other reply goes to Reply-To (or From) and,
    for reply-all, also to the original To and Cc.
    """

    def parse(*headers: str) -> list[tuple[str, str]]:
        return [(name, address) for name, address in getaddresses([h for h in headers if h]) if address]

    mine = me.lower()
    if any(address.lower() == mine for _, address in parse(original.get("from", ""))):
        to = parse(original.get("to", ""))
    else:
        to = parse(original.get("reply_to") or original.get("from", ""))
        if reply_all:
            to += parse(original.get("to", ""))
    cc = parse(original.get("cc", "")) if reply_all else []

    seen = {mine}

    def keep(pairs: list[tuple[str, str]]) -> list[str]:
        kept = []
        for name, address in pairs:
            if address.lower() not in seen:
                seen.add(address.lower())
                kept.append(formataddr((name, address)))
        return kept

    to_list, cc_list = keep(to), keep(cc)
    if not to_list:  # a note to self: reply to self
        to_list = [formataddr(pair) for pair in parse(original.get("from", ""))]
    return ", ".join(to_list), ", ".join(cc_list) or None


@mcp.tool()
@_states_account
def gmail_create_reply_draft(
    message_id: str,
    body: str,
    reply_all: bool = False,
    account: str | None = None,
) -> str | dict:
    """
    Create a draft reply in an existing email thread without sending it.

    Recipients follow Gmail: the sender (or its Reply-To); with reply_all also
    the original To and Cc; a reply to a message this mailbox sent goes to that
    message's recipients. The mailbox's own address is never added. The result
    echoes the final `to` and `cc`.

    Discovery: run `gmail_list_inbox` or `gmail_search_emails` first to obtain `message_id` values.

    Args:
        message_id: The ID of the message to reply to (a mail.google.com link ending in that ID is accepted)
        body: Reply body text (plain text)
        reply_all: If True, reply to all recipients (default: False, reply only to sender)
        account: Mailbox email (the signed-in emails are named in this argument's schema); default account when omitted

    Use this for: safely composing a reply draft within an existing Gmail thread.
    NOT for: sending an already-created draft -> see `gmail_send_draft`.
    NOT for: composing a new standalone email with explicit recipients and subject -> see `gmail_create_draft`.
    NOT for: finding candidate messages or message IDs → see `gmail_search_emails`.
    NOT for: reading message content without replying → see `gmail_read_email`.
    """
    message_id, refused = _message_ref(
        message_id,
        tool="gmail_create_reply_draft",
        args={"body": body, "reply_all": reply_all},
        account=account,
    )
    if refused:
        return refused
    try:
        service = gmail_client.authenticate(account)

        # Get the original message
        original = gmail_client.get_message(service, message_id)

        reply_to, reply_cc = _reply_recipients(
            original, google_accounts.resolve(account), reply_all
        )

        # Build subject with Re: prefix if not already present
        subject = original['subject']
        if not subject.lower().startswith('re:'):
            subject = f"Re: {subject}"

        # Build References header (chain of Message-IDs)
        references = original.get('references', '')
        if original.get('message_id'):
            if references:
                references = f"{references} {original['message_id']}"
            else:
                references = original['message_id']

        message = gmail_client.create_message(
            to=reply_to,
            subject=subject,
            body=body,
            cc=reply_cc,
            thread_id=original['threadId'],
            in_reply_to=original.get('message_id'),
            references=references
        )

        draft = gmail_client.create_draft(service, message)
        confirmation = _draft_send_confirmation(draft["id"])

        return {
            "status": "draft_created",
            "draft_id": draft["id"],
            "thread_id": original["threadId"],
            "to": reply_to,
            "cc": reply_cc or "",
            "message": "Reply draft created. Review it, then call gmail_send_draft with confirm_token to send.",
            "confirm_token": confirmation["confirm_token"],
            "next_actions": confirmation["next_actions"],
        }
    except Exception as e:
        return _unless_elsewhere(
            e,
            _exception_envelope(e, suggested_tool_calls=_message_discovery_hint()),
            what=f"Message {message_id}",
            tool="gmail_create_reply_draft",
            args={"message_id": message_id, "body": body, "reply_all": reply_all},
            account=account,
            probe=lambda service: gmail_client.find_message(service, message_id),
            invalid=_invalid_message_id(message_id),
        )


@mcp.tool()
@_states_account
def gmail_manage_labels(
    message_id: str,
    add_labels: Optional[str] = None,
    remove_labels: Optional[str] = None,
    account: str | None = None,
) -> str | dict:
    """
    Add or remove labels from an email.

    Args:
        message_id: The ID of the message to modify (a mail.google.com link ending in that ID is accepted)
        add_labels: Comma-separated labels to add (e.g., "STARRED,IMPORTANT" or "Work,Urgent")
        remove_labels: Comma-separated labels to remove (e.g., "INBOX,UNREAD")
        account: Mailbox email (the signed-in emails are named in this argument's schema); default account when omitted

    Common labels:
        - STARRED: Star the message
        - IMPORTANT: Mark as important
        - UNREAD: Mark as unread (remove to mark as read)
        - INBOX: In inbox (remove to archive)
        - TRASH: In trash
        - SPAM: In spam

    Discovery: use gmail_list_inbox or gmail_search_emails first to find the
    message_id, and gmail_list_labels to verify custom label names.

    Sibling tools: use gmail_manage_labels_bulk for multiple messages.
    """
    message_id, refused = _message_ref(
        message_id,
        tool="gmail_manage_labels",
        args={
            key: value
            for key, value in (("add_labels", add_labels), ("remove_labels", remove_labels))
            if value is not None
        },
        account=account,
    )
    if refused:
        return refused
    try:
        service = gmail_client.authenticate(account)

        # Parse and resolve label names to IDs
        add_ids = []
        remove_ids = []

        if add_labels:
            for label_name in add_labels.split(','):
                label_name = label_name.strip()
                label_id = gmail_client.get_label_id(service, label_name)
                if label_id:
                    add_ids.append(label_id)
                else:
                    return _label_not_found(label_name, service)

        if remove_labels:
            for label_name in remove_labels.split(','):
                label_name = label_name.strip()
                label_id = gmail_client.get_label_id(service, label_name)
                if label_id:
                    remove_ids.append(label_id)
                else:
                    return _label_not_found(label_name, service)

        if not add_ids and not remove_ids:
            return ToolError(
                error_class="NoLabelsSpecified",
                message="No labels specified to add or remove.",
                names_correction={"add_labels": "Comma-separated Gmail label names", "remove_labels": "Comma-separated Gmail label names"},
                suggested_tool_calls=[{"name": "gmail_list_labels", "args": {}}],
            ).to_envelope()

        result = gmail_client.modify_labels(
            service,
            message_id,
            add_labels=add_ids if add_ids else None,
            remove_labels=remove_ids if remove_ids else None
        )

        actions = []
        if add_ids:
            actions.append(f"Added: {', '.join(add_ids)}")
        if remove_ids:
            actions.append(f"Removed: {', '.join(remove_ids)}")

        restore_token = _make_restore_token(
            {
                "operation": "gmail_manage_labels",
                "message_id": message_id,
                "undo_add_label_ids": remove_ids,
                "undo_remove_label_ids": add_ids,
                "account": google_accounts.resolve(account),
            }
        )
        return {
            "status": "ok",
            "message": f"Labels updated successfully: {'; '.join(actions)}",
            "message_id": message_id,
            "current_labels": result.get("labelIds", []),
            "restore_token": restore_token,
            "undo_tool": "gmail_restore_email",
        }
    except Exception as e:
        return _unless_elsewhere(
            e,
            _exception_envelope(e, suggested_tool_calls=_message_discovery_hint() + [{"name": "gmail_list_labels", "args": {}}]),
            what=f"Message {message_id}",
            tool="gmail_manage_labels",
            args={
                key: value
                for key, value in (
                    ("message_id", message_id),
                    ("add_labels", add_labels),
                    ("remove_labels", remove_labels),
                )
                if value is not None
            },
            account=account,
            probe=lambda service: gmail_client.find_message(service, message_id),
            invalid=_invalid_message_id(message_id),
        )


@mcp.tool()
@_states_account
def gmail_manage_labels_bulk(
    items: list[dict[str, Any]],
    account: str | None = None,
) -> dict:
    """
    Add or remove labels on multiple emails with per-message results.

    Each item accepts message_id, add_labels, and remove_labels using the same label syntax as
    gmail_manage_labels. Successful items include their own restore_token for gmail_restore_email.

    Args:
        items: Per-message label changes, e.g. [{"message_id": "1a21e84615a17ce9", "add_labels": "Work", "remove_labels": "INBOX"}]
        account: Mailbox email (the signed-in emails are named in this argument's schema); default account when omitted

    Discovery: take each message_id from gmail_search_emails or gmail_list_inbox,
    and label names from gmail_list_labels.
    """
    results: list[dict[str, Any]] = []
    for raw_item in items or []:
        item = _bulk_dict_item(raw_item)
        try:
            result = gmail_manage_labels(
                message_id=str(item.get("message_id") or ""),
                add_labels=item.get("add_labels"),
                remove_labels=item.get("remove_labels"),
                account=account,
            )
        except Exception as exc:
            results.append(
                _bulk_error(
                    item,
                    _exception_envelope(
                        exc,
                        suggested_tool_calls=_message_discovery_hint() + [{"name": "gmail_list_labels", "args": {}}],
                    ),
                    error_class=type(exc).__name__,
                )
            )
            continue

        if isinstance(result, dict) and result.get("status") == "ok":
            results.append({"status": "ok", "item": item, "result": result})
        else:
            results.append(_bulk_error(item, result))
    return _bulk_result("gmail_manage_labels_bulk", results)


@mcp.tool()
@_states_account
def gmail_delete_email(
    message_id: str,
    permanent: bool = False,
    account: str | None = None,
) -> str | dict:
    """
    Delete an email by moving it to Trash, where gmail_restore_email can bring it back.

    Args:
        message_id: The ID of the message to delete (a mail.google.com link ending in that ID is accepted)
        permanent: Permanent deletion needs full Gmail access, which this server's sign-in does not grant; True is refused with the Trash call to make instead. Default False (move to Trash)
        account: Mailbox email (the signed-in emails are named in this argument's schema); default account when omitted

    Discovery: use gmail_list_inbox, gmail_search_emails, or gmail_read_email
    first to verify the message_id before deleting.

    Sibling tool: gmail_delete_filter deletes a filter definition, not a message.
    """
    message_id, refused = _message_ref(
        message_id, tool="gmail_delete_email", args={"permanent": permanent}, account=account
    )
    if refused:
        return refused
    try:
        if permanent and gmail_client.FULL_MAIL_SCOPE not in gmail_client.token_scopes(account):
            return ToolError(
                error_class="PermanentDeleteUnavailable",
                message=(
                    "Permanent delete needs full Gmail access (https://mail.google.com/), which "
                    "this sign-in does not grant. Move the message to Trash instead: "
                    "gmail_restore_email can undo that, and Gmail empties Trash after 30 days."
                ),
                names_correction={"permanent": "Use permanent=false."},
                suggested_tool_calls=[
                    {"name": "gmail_delete_email", "args": {"message_id": message_id, "permanent": False}}
                ],
            ).to_envelope()

        service = gmail_client.authenticate(account)

        if permanent:
            gmail_client.delete_message(service, message_id)
            return {
                "status": "ok",
                "message": f"Message {message_id} permanently deleted. This cannot be undone.",
                "message_id": message_id,
                "undo_available": False,
                "restore_token": None,
            }
        else:
            result = gmail_client.trash_message(service, message_id)
            restore_token = _make_restore_token(
                {
                    "operation": "gmail_trash",
                    "message_id": message_id,
                    "account": google_accounts.resolve(account),
                }
            )
            return {
                "status": "ok",
                "message": f"Message {message_id} moved to trash.",
                "message_id": message_id,
                "labels": result.get("labelIds", []),
                "restore_token": restore_token,
                "undo_tool": "gmail_restore_email",
            }
    except Exception as e:
        return _unless_elsewhere(
            e,
            _exception_envelope(e, suggested_tool_calls=_message_discovery_hint()),
            what=f"Message {message_id}",
            tool="gmail_delete_email",
            args={"message_id": message_id, "permanent": permanent},
            account=account,
            probe=lambda service: gmail_client.find_message(service, message_id),
            invalid=_invalid_message_id(message_id),
        )


@mcp.tool()
def gmail_restore_email(restore_token: str) -> dict:
    """
    Undo gmail_delete_email trash moves or gmail_manage_labels changes.

    The token remembers the mailbox and the message, so this tool takes no
    `account`; the result names the mailbox it acted on.

    Args:
        restore_token: Token returned by gmail_delete_email or gmail_manage_labels (also inside each successful gmail_manage_labels_bulk item)
    """
    try:
        payload = _parse_restore_token(restore_token)
        service = gmail_client.authenticate(payload.get("account"))
        email = google_accounts.resolve(payload.get("account"))
        operation = payload.get("operation")
        message_id = str(payload.get("message_id") or "")
        if not message_id:
            raise ValueError("restore_token is missing message_id")

        if operation == "gmail_trash":
            result = gmail_client.untrash_message(service, message_id)
            return {
                "status": "ok",
                "operation": operation,
                "message": f"Message {message_id} restored from trash.",
                "message_id": message_id,
                "labels": result.get("labelIds", []),
                "account": email,
            }

        if operation == "gmail_manage_labels":
            result = gmail_client.modify_labels(
                service,
                message_id,
                add_labels=list(payload.get("undo_add_label_ids") or []) or None,
                remove_labels=list(payload.get("undo_remove_label_ids") or []) or None,
            )
            return {
                "status": "ok",
                "operation": operation,
                "message": f"Label changes restored for message {message_id}.",
                "message_id": message_id,
                "labels": result.get("labelIds", []),
                "account": email,
            }

        raise ValueError("restore_token operation is not supported by gmail_restore_email")
    except Exception as e:
        return _exception_envelope(e, suggested_tool_calls=_message_discovery_hint())


@mcp.tool()
@_states_account
def gmail_create_label(
    name: str,
    message_list_visibility: str = "show",
    label_list_visibility: str = "labelShow",
    account: str | None = None,
) -> dict:
    """
    Idempotently create a Gmail label, including nested names such as Parent/Child.

    Visibility is applied only when a new label is created. Allowed
    message_list_visibility values are show and hide; allowed
    label_list_visibility values are labelShow, labelShowIfUnread, and labelHide.

    Args:
        name: Label name; use / for nesting, e.g. "Receipts/2026". Matching an existing label ignores case
        message_list_visibility: show or hide, for messages with this label in the message list (default show)
        label_list_visibility: labelShow, labelShowIfUnread or labelHide, for the label in the label list (default labelShow)
        account: Mailbox email (the signed-in emails are named in this argument's schema); default account when omitted

    Discovery: use gmail_list_labels to inspect names before supplying required name.

    Sibling tools: use gmail_create_filter to apply the label automatically, or
    gmail_list_labels to inspect existing labels.
    """
    stripped_name = name.strip()
    if not stripped_name:
        return ToolError(
            error_class="InvalidLabelName",
            message="Label name must contain at least one non-whitespace character.",
            names_correction={"name": "Provide a non-empty Gmail label name."},
            suggested_tool_calls=[{"name": "gmail_list_labels", "args": {}}],
        ).to_envelope()
    if message_list_visibility not in gmail_client._MESSAGE_VISIBILITY:
        return ToolError(
            error_class="InvalidVisibility",
            message=(
                "message_list_visibility must be one of: "
                + ", ".join(sorted(gmail_client._MESSAGE_VISIBILITY))
            ),
            names_correction={
                "message_list_visibility": "Use show or hide.",
            },
            suggested_tool_calls=[],
        ).to_envelope()
    if label_list_visibility not in gmail_client._LABEL_VISIBILITY:
        return ToolError(
            error_class="InvalidVisibility",
            message=(
                "label_list_visibility must be one of: "
                + ", ".join(sorted(gmail_client._LABEL_VISIBILITY))
            ),
            names_correction={
                "label_list_visibility": (
                    "Use labelShow, labelShowIfUnread, or labelHide."
                ),
            },
            suggested_tool_calls=[],
        ).to_envelope()

    try:
        service = gmail_client.authenticate(account)
        result = gmail_client.resolve_or_create_label(
            service,
            stripped_name,
            message_list_visibility,
            label_list_visibility,
        )
        if result["created"]:
            message = f"Label {result['name']} created."
        else:
            message = (
                f"Label {result['name']} already existed; requested visibility "
                "was not applied to the pre-existing label."
            )
        return {
            "status": "ok",
            "label_id": result["id"],
            "name": result["name"],
            "created": result["created"],
            "visibility_applied": result["created"],
            "message": message,
        }
    except Exception as e:
        return _exception_envelope(
            e,
            suggested_tool_calls=[{"name": "gmail_list_labels", "args": {}}],
        )


@mcp.tool()
@_states_account
def gmail_create_filter(
    from_address: Optional[str] = None,
    to_address: Optional[str] = None,
    subject: Optional[str] = None,
    query: Optional[str] = None,
    negated_query: Optional[str] = None,
    has_attachment: bool = False,
    exclude_chats: bool = False,
    add_labels: Optional[str] = None,
    remove_labels: Optional[str] = None,
    skip_inbox: bool = False,
    mark_read: bool = False,
    never_spam: bool = False,
    mark_important: bool = False,
    star: bool = False,
    account: str | None = None,
) -> dict:
    """
    Create an idempotent Gmail filter from criteria and label actions.

    Label names in add_labels and remove_labels are comma-separated. Missing
    add labels are created after validation; remove labels must already exist.

    A filter needs at least one criterion and at least one action.

    Args:
        from_address: Criterion: sender address or Gmail expression, e.g. "news@example.com"
        to_address: Criterion: recipient address
        subject: Criterion: words in the subject
        query: Criterion: any Gmail search query, e.g. "list:digest.example.com"
        negated_query: Criterion: Gmail search query the message must NOT match
        has_attachment: Criterion: only messages with an attachment
        exclude_chats: Criterion: leave chat messages out
        add_labels: Action: comma-separated label names to apply (missing ones are created)
        remove_labels: Action: comma-separated label names to remove (must exist)
        skip_inbox: Action: archive (remove INBOX)
        mark_read: Action: mark as read (remove UNREAD)
        never_spam: Action: never send to Spam (remove SPAM)
        mark_important: Action: mark important (add IMPORTANT)
        star: Action: star (add STARRED)
        account: Mailbox email (the signed-in emails are named in this argument's schema); default account when omitted

    Sibling tools: use gmail_create_label to configure label visibility first,
    gmail_list_filters to inspect definitions, and gmail_delete_filter to remove one.
    """
    try:
        service = gmail_client.authenticate(account)
        if not _settings_scope_ok(account):
            return _reauth_required_envelope(account)

        criteria: dict[str, Any] = {}
        for key, value in (
            ("from", from_address),
            ("to", to_address),
            ("subject", subject),
            ("query", query),
            ("negatedQuery", negated_query),
        ):
            if value:
                criteria[key] = value
        if has_attachment:
            criteria["hasAttachment"] = True
        if exclude_chats:
            criteria["excludeChats"] = True

        remove_names = [
            token.strip()
            for token in (remove_labels or "").split(",")
            if token.strip()
        ]
        if skip_inbox:
            remove_names.append("INBOX")
        if mark_read:
            remove_names.append("UNREAD")
        if never_spam:
            remove_names.append("SPAM")

        remove_ids: list[str] = []
        remove_id_names: dict[str, str] = {}
        for label_name in remove_names:
            label_id = gmail_client.get_label_id(service, label_name)
            if not label_id:
                return _label_not_found(label_name, service)
            remove_ids.append(label_id)
            remove_id_names.setdefault(label_id, label_name)

        add_names = [
            token.strip()
            for token in (add_labels or "").split(",")
            if token.strip()
        ]
        if mark_important:
            add_names.append("IMPORTANT")
        if star:
            add_names.append("STARRED")

        add_ids: list[str] = []
        add_id_names: dict[str, str] = {}
        missing_add_names: list[str] = []
        for label_name in add_names:
            label_id = gmail_client.get_label_id(service, label_name)
            if label_id:
                add_ids.append(label_id)
                add_id_names.setdefault(label_id, label_name)
            else:
                missing_add_names.append(label_name)

        if not criteria or (not add_names and not remove_names):
            return ToolError(
                error_class="EmptyFilter",
                message="A filter requires at least one criterion and one action.",
                names_correction={
                    "criteria": "Provide a sender, recipient, subject, query, or criteria flag.",
                    "action": "Provide a label action or convenience action flag.",
                },
                suggested_tool_calls=[{"name": "gmail_list_filters", "args": {}}],
            ).to_envelope()

        conflict_ids = set(add_ids).intersection(remove_ids)
        if conflict_ids:
            conflict_id = next(
                label_id for label_id in add_ids if label_id in conflict_ids
            )
            offender = add_id_names.get(
                conflict_id,
                remove_id_names.get(conflict_id, conflict_id),
            )
            return ToolError(
                error_class="ConflictingLabels",
                message=(
                    f"Label {offender} resolves to {conflict_id} and cannot be "
                    "both added and removed by the same filter."
                ),
                names_correction={
                    "add_labels": "Remove the label from either add_labels or remove_labels.",
                },
                suggested_tool_calls=[{"name": "gmail_list_labels", "args": {}}],
            ).to_envelope()

        resolved_labels: list[dict[str, Any]] = []
        for label_name in missing_add_names:
            resolved = gmail_client.resolve_or_create_label(service, label_name)
            add_ids.append(resolved["id"])
            resolved_labels.append(
                {
                    "name": resolved["name"],
                    "id": resolved["id"],
                    "created": resolved["created"],
                }
            )

        add_ids = list(dict.fromkeys(add_ids))
        remove_ids = list(dict.fromkeys(remove_ids))
        action: dict[str, list[str]] = {}
        if add_ids:
            action["addLabelIds"] = add_ids
        if remove_ids:
            action["removeLabelIds"] = remove_ids

        def canonical(candidate: dict[str, Any]) -> tuple[dict, dict]:
            candidate_action = candidate.get("action", {})
            return (
                candidate.get("criteria", {}),
                {
                    key: sorted(candidate_action[key])
                    for key in ("addLabelIds", "removeLabelIds")
                    if candidate_action.get(key)
                },
            )

        wanted = canonical({"criteria": criteria, "action": action})
        for existing in gmail_client.list_filters(service):
            if canonical(existing) == wanted:
                return {
                    "status": "ok",
                    "filter_id": existing["id"],
                    "created": False,
                    "criteria": criteria,
                    "action": action,
                    "resolved_labels": resolved_labels,
                    "message": f"Equivalent filter {existing['id']} already exists.",
                }

        made = gmail_client.create_filter(service, criteria, action)
        return {
            "status": "ok",
            "filter_id": made["id"],
            "created": True,
            "criteria": criteria,
            "action": action,
            "resolved_labels": resolved_labels,
            "message": f"Filter {made['id']} created.",
        }
    except Exception as e:
        return _filter_exception_envelope(e, account)


@mcp.tool()
@_states_account
def gmail_list_filters(account: str | None = None) -> dict:
    """
    List Gmail filters and annotate their action label IDs with label names.

    Args:
        account: Mailbox email (the signed-in emails are named in this argument's schema); default account when omitted

    Sibling tools: use gmail_create_filter to add a definition and
    gmail_delete_filter to preview or delete a discovered filter. Use
    gmail_list_labels for label names and gmail_list_inbox for matching messages.
    """
    try:
        service = gmail_client.authenticate(account)
        if not _settings_scope_ok(account):
            return _reauth_required_envelope(account)

        raw_filters = gmail_client.list_filters(service)
        labels = gmail_client.get_labels(service)
        label_names = {label["id"]: label["name"] for label in labels}
        filters = []
        for item in raw_filters:
            action = item.get("action", {})
            filters.append(
                {
                    "id": item["id"],
                    "criteria": item.get("criteria", {}),
                    "action": action,
                    "action_label_names": {
                        "addLabelIds": [
                            label_names.get(label_id, label_id)
                            for label_id in action.get("addLabelIds", [])
                        ],
                        "removeLabelIds": [
                            label_names.get(label_id, label_id)
                            for label_id in action.get("removeLabelIds", [])
                        ],
                    },
                }
            )
        return {"status": "ok", "count": len(filters), "filters": filters}
    except Exception as e:
        return _filter_exception_envelope(e, account)


@mcp.tool()
@_states_account
def gmail_delete_filter(
    filter_id: str,
    dry_run: bool = False,
    account: str | None = None,
) -> dict:
    """
    Preview or delete a Gmail filter while preserving its raw restore recipe.

    Args:
        filter_id: The `id` of a filter returned by gmail_list_filters
        dry_run: If True, return the filter and its restore recipe without deleting it (default False)
        account: Mailbox email (the signed-in emails are named in this argument's schema); default account when omitted

    Discovery: use gmail_list_filters to find and verify the required filter_id.

    The restore recipe must be mapped to gmail_create_filter arguments; raw keys
    such as from and addLabelIds are not accepted directly. Sibling destructive
    tool gmail_delete_email deletes messages, not filter definitions.
    """
    try:
        service = gmail_client.authenticate(account)
        if not _settings_scope_ok(account):
            return _reauth_required_envelope(account)

        try:
            existing = gmail_client.get_filter(service, filter_id)
        except Exception as e:
            if _is_not_found(e):
                return _unless_elsewhere(
                    e,
                    ToolError(
                        error_class="FilterNotFound",
                        message=f"Filter not found: {filter_id}",
                        names_correction={
                            "filter_id": "Run gmail_list_filters and use a returned filter ID.",
                        },
                        suggested_tool_calls=[{"name": "gmail_list_filters", "args": {}}],
                    ).to_envelope(),
                    what=f"Filter {filter_id}",
                    tool="gmail_delete_filter",
                    args={"filter_id": filter_id, "dry_run": dry_run},
                    account=account,
                    probe=lambda service: gmail_client.get_filter(service, filter_id),
                )
            raise

        restore_recipe = {
            "criteria": existing.get("criteria", {}),
            "action": existing.get("action", {}),
        }
        if dry_run:
            return {
                "status": "ok",
                "dry_run": True,
                "filter": existing,
                "would_delete": filter_id,
                "restore_recipe": restore_recipe,
            }

        try:
            gmail_client.delete_filter(service, filter_id)
        except Exception as e:
            if (
                getattr(getattr(e, "resp", None), "status", None) == 404
            ):
                return ToolError(
                    error_class="FilterNotFound",
                    message=f"Filter not found: {filter_id}",
                    names_correction={
                        "filter_id": "Run gmail_list_filters and use a returned filter ID.",
                    },
                    suggested_tool_calls=[{"name": "gmail_list_filters", "args": {}}],
                ).to_envelope()
            raise

        return {
            "status": "ok",
            "filter_id": filter_id,
            "deleted_filter": existing,
            "restore_recipe": restore_recipe,
            "message": (
                "Filter deleted. To recreate it, map raw Gmail restore_recipe "
                "fields to gmail_create_filter arguments (for example, from to "
                "from_address and label IDs to label names)."
            ),
        }
    except Exception as e:
        return _filter_exception_envelope(e, account)


# Main entry point
def main():
    mcp.run()


if __name__ == "__main__":
    main()
