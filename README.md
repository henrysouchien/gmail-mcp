# gmail-mcp

MCP server for Gmail and the account's Google contacts.

## Tools

| Tool | Description |
|------|-------------|
| `gmail_list_accounts` | List the Gmail accounts the server can act on |
| `gmail_list_labels` | List system and user Gmail labels |
| `gmail_list_inbox` | List messages from a label (optionally unread only) |
| `gmail_search_emails` | Search emails with Gmail query syntax (newest first, up to 100 per call) |
| `gmail_search_contacts` | Search saved contacts by name, email or phone, or list the most recently changed |
| `gmail_read_email` | Read a full email by message ID or a mail.google.com link ending in one |
| `gmail_create_draft` | Compose a new email draft |
| `gmail_create_reply_draft` | Compose a reply draft for a message/thread |
| `gmail_send_draft` | Preview a draft (no token) or send it (with its confirmation token) |
| `gmail_manage_labels` | Add or remove labels on a message |
| `gmail_manage_labels_bulk` | Add or remove labels on multiple messages |
| `gmail_delete_email` | Move a message to trash (permanent delete is refused: the sign-in lacks full Gmail access) |
| `gmail_restore_email` | Undo a trash move or label change with its restore token |
| `gmail_create_label` | Create a label (idempotent, nested names allowed) |
| `gmail_create_filter` | Create a filter (idempotent) |
| `gmail_list_filters` | List filters with their label names |
| `gmail_delete_filter` | Preview or delete a filter, returning a restore recipe |

### Accounts

Every tool except `gmail_list_accounts` and `gmail_restore_email` takes an
optional `account` email; omit it for the default account. The schema
description of `account` names the signed-in emails, so no discovery call is
needed. The restore token remembers the mailbox it came from (the resolved
email, even when `account` was omitted).

- Every result names its mailbox: dict results carry `"account"`, text
  results start with `Account: <email>`. Every follow-up call a result
  carries (`suggested_tool_calls`, `next_actions`) names that mailbox too.
- An `account` that is not a signed-in email (`personal`, `all`, a typo) is
  answered with an `UnknownAccount` error whose `suggested_tool_calls` repeat
  the call for the closest email, or for each signed-in email. Nothing runs.
- A message, draft or filter ID that Gmail does not know in the chosen
  mailbox is looked up (read-only) in the other one. If it is there, the reply
  is an `InOtherAccount` error whose `suggested_tool_calls` repeat the call
  with that `account`; otherwise the not-found error says both were checked.
- A search with no hits counts matches in the other mailbox and gives the
  exact call when there are some, or lists next steps when there are none.

### Messages, drafts and replies

- `message_id` accepts the `ID:` from search and list results, or a
  mail.google.com link ending in such a hex ID (`#inbox/<id>`, `#all/<id>`,
  `th=`, `permmsgid=msg-f:`). A link to `/mail/u/<other email>/` is answered
  with `InOtherAccount`. The newer `FMfcg…` web links carry no API ID and get
  `InvalidMessageId`, which says to find the message with `gmail_search_emails`.
- Search and list results say `N shown, newest first`, add a line when more
  messages match, and show previews as plain text. `max_results` runs from 1
  to 100; larger values are capped and 0 is refused with the corrected call.
- `gmail_send_draft` without `confirm_token` (or with a wrong one) sends
  nothing: it returns a `preview` of the draft (to, cc, bcc, subject, start of
  the body) and the exact send call in `next_actions`. A draft in the other
  mailbox is redirected to that preview, never straight to a send.
- Reply drafts never address the mailbox itself; a reply to a message the
  mailbox sent goes to that message's recipients. The result echoes `to` and `cc`.

### Arguments

An argument a tool does not declare is refused with an `UnknownArgument`
error that lists the valid names and the one probably meant (`id` →
`message_id`, `q` → `query`, `limit` → `max_results`, `name` → `query`, ...),
with the corrected call in `suggested_tool_calls`, instead of being silently
dropped. Search operators passed as arguments (`from`, `to`, `after`,
`before`, `label`, `subject`, `unread`) are pointed at `query`, e.g.
`query="from:amazon"`.

## Setup

### Prerequisites
- Python 3.10+
- Gmail account with API access
- OAuth desktop client credentials from Google Cloud Console

### Installation
```bash
git clone https://github.com/<your-user>/gmail-mcp.git
cd gmail-mcp
"$(uv python find --system --managed-python 3.13.15)" -m venv --copies venv
venv/bin/python -m pip install -e .
```

### Authentication
Google sign-ins live outside the repository in `~/.config/google-accounts`
(`GOOGLE_ACCOUNTS_DIR` relocates it), one token per account, shared with the
other Google MCP servers on this machine:

- `credentials.json`: OAuth desktop client JSON from Google Cloud Console.
- `default`: email of the account used when a tool names none
  (`GOOGLE_DEFAULT_ACCOUNT` overrides it for one process).
- `<email>.json`: that account's token, written by the login command.

Sign in each account once; the first one becomes the default:
```bash
venv/bin/python -m src.google_accounts login you@example.com
venv/bin/python -m src.google_accounts list
```
The server never opens a browser itself: a missing account or scope is
reported with the login command to run.

### Claude Code Configuration
Add to `~/.claude.json`:

```json
{
  "mcpServers": {
    "gmail-mcp": {
      "type": "stdio",
      "command": "/path/to/gmail-mcp/venv/bin/python",
      "args": ["/path/to/gmail-mcp/run_server.py"]
    }
  }
}
```

## Development

```bash
venv/bin/python -c "from src.server import mcp; print(sorted(mcp._tool_manager._tools))"
venv/bin/python scripts/mcp_lint.py --all
venv/bin/python run_server.py
```

## License
MIT
