# gmail-mcp

MCP server for Gmail operations.

## Tools

| Tool | Description |
|------|-------------|
| `gmail_list_accounts` | List the Gmail accounts the server can act on |
| `gmail_list_labels` | List system and user Gmail labels |
| `gmail_list_inbox` | List messages from a label (optionally unread only) |
| `gmail_search_emails` | Search emails with Gmail query syntax |
| `gmail_read_email` | Read a full email by message ID |
| `gmail_create_draft` | Compose a new email draft |
| `gmail_create_reply_draft` | Compose a reply draft for a message/thread |
| `gmail_send_draft` | Send an existing draft after review with its confirmation token |
| `gmail_manage_labels` | Add or remove labels on a message |
| `gmail_manage_labels_bulk` | Add or remove labels on multiple messages |
| `gmail_delete_email` | Move message to trash or permanently delete |

Every `gmail_*` tool takes an optional `account` email. Omit it for the default
account; `gmail_list_accounts` names the configured ones.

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
venv/bin/python -c "from src.server import mcp; print([t.name for t in mcp._tool_manager._tools.values()])"
venv/bin/python run_server.py
```

## License
MIT
