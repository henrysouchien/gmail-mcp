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
1. Save OAuth credentials outside the repository at
   `~/.config/gmail-mcp/gmail_credentials.json` and restrict the file to your user:
```bash
mkdir -p ~/.config/gmail-mcp
chmod 700 ~/.config/gmail-mcp
chmod 600 ~/.config/gmail-mcp/gmail_credentials.json
```
2. Run initial authentication once:
```bash
venv/bin/python -c "from src import gmail_client; gmail_client.authenticate()"
```
3. Complete browser consent. The token cache is written to
   `~/.config/gmail-mcp/gmail_token.pickle` with mode `0600`.

Set `GMAIL_CONFIG_DIR` to relocate both defaults, or use
`GMAIL_CREDENTIALS_FILE` and `GMAIL_TOKEN_FILE` for per-process overrides.

Additional Gmail accounts: create `~/.config/gmail-mcp/accounts/<email>/`,
optionally add that account's own OAuth client as `credentials.json` inside it
(otherwise `gmail_credentials.json` is used), then bootstrap it:
```bash
venv/bin/python -c "from src import gmail_client; gmail_client.authenticate('you@example.com')"
```
`GMAIL_ACCOUNTS_DIR` relocates the accounts directory.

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
