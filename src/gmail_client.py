"""
Gmail API client for MCP server.
Handles authentication and API operations.
"""

import base64
import re
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import Optional

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from . import google_accounts

# Every tool needs these; filter tools also need SETTINGS_SCOPE, checked per call.
SCOPES = [
    'https://www.googleapis.com/auth/gmail.readonly',   # Read emails/labels
    'https://www.googleapis.com/auth/gmail.send',       # Send emails
    'https://www.googleapis.com/auth/gmail.modify',     # Modify labels, trash
    'https://www.googleapis.com/auth/gmail.labels',     # Manage labels
]

SETTINGS_SCOPE = 'https://www.googleapis.com/auth/gmail.settings.basic'  # Manage filters
CONTACTS_SCOPE = 'https://www.googleapis.com/auth/contacts.readonly'  # gmail_search_contacts
FULL_MAIL_SCOPE = 'https://mail.google.com/'  # Permanent delete; not requested by the login command
_PERSON_FIELDS = 'names,emailAddresses,phoneNumbers,organizations'
_SYSTEM_LABELS = [
    'INBOX', 'SENT', 'DRAFT', 'TRASH', 'SPAM', 'STARRED',
    'IMPORTANT', 'UNREAD', 'CATEGORY_PERSONAL',
    'CATEGORY_SOCIAL', 'CATEGORY_PROMOTIONS',
    'CATEGORY_UPDATES', 'CATEGORY_FORUMS',
]
_LABEL_VISIBILITY = {'labelShow', 'labelShowIfUnread', 'labelHide'}
_MESSAGE_VISIBILITY = {'show', 'hide'}


def list_accounts() -> list[dict]:
    """List configured accounts; the default one is used when none is named."""
    return google_accounts.list_accounts()


def authenticate(account: Optional[str] = None):
    """Return a Gmail service for an account email (default account when omitted)."""
    creds = google_accounts.credentials(account, SCOPES)
    return build('gmail', 'v1', credentials=creds)


def get_labels(service) -> list[dict]:
    """Get all labels (folders) in the mailbox."""
    results = service.users().labels().list(userId='me').execute()
    return results.get('labels', [])


def get_label_id(service, label_name: str) -> Optional[str]:
    """Get label ID from label name. Handles both system and user labels."""
    # System labels have name == id (e.g., INBOX, SENT, TRASH)
    if label_name.upper() in _SYSTEM_LABELS:
        return label_name.upper()

    # For user labels, look up by name
    labels = get_labels(service)
    for label in labels:
        if label['name'].lower() == label_name.lower():
            return label['id']

    return None


def create_label(
    service,
    name: str,
    message_list_visibility: str = 'show',
    label_list_visibility: str = 'labelShow',
) -> dict:
    """Create a Gmail user label with the requested visibility settings."""
    body = {
        'name': name,
        'messageListVisibility': message_list_visibility,
        'labelListVisibility': label_list_visibility,
    }
    return service.users().labels().create(userId='me', body=body).execute()


def find_label(service, name: str) -> Optional[dict]:
    """Return a case-insensitive matching label resource, or None.

    System labels return a synthetic resource with id, name, and system type.
    """
    upper_name = name.upper()
    if upper_name in _SYSTEM_LABELS:
        return {'id': upper_name, 'name': upper_name, 'type': 'system'}

    for label in get_labels(service):
        if label['name'].lower() == name.lower():
            return label
    return None


def resolve_or_create_label(
    service,
    name: str,
    message_list_visibility: str = 'show',
    label_list_visibility: str = 'labelShow',
) -> dict:
    """Resolve or create a label and return its stored name and creation status.

    Visibility is forwarded only when creating. A concurrent-create 409 falls
    back to lookup so nested names and parallel actors remain idempotent.
    """
    existing = find_label(service, name)
    if existing:
        return {'id': existing['id'], 'name': existing['name'], 'created': False}

    try:
        made = create_label(
            service,
            name,
            message_list_visibility,
            label_list_visibility,
        )
    except HttpError as exc:
        if getattr(exc, 'resp', None) is not None and exc.resp.status == 409:
            existing = find_label(service, name)
            if existing:
                return {
                    'id': existing['id'],
                    'name': existing['name'],
                    'created': False,
                }
        raise

    return {'id': made['id'], 'name': made['name'], 'created': True}


def token_scopes(account: Optional[str] = None) -> list[str]:
    """Return the scopes granted to an account's token."""
    return google_accounts.token_scopes(account)


def create_filter(service, criteria: dict, action: dict) -> dict:
    """Create a Gmail filter from raw Gmail criteria and action dictionaries."""
    return service.users().settings().filters().create(
        userId='me',
        body={'criteria': criteria, 'action': action},
    ).execute()


def list_filters(service) -> list[dict]:
    """List all Gmail filters for the authenticated user."""
    result = service.users().settings().filters().list(userId='me').execute()
    return result.get('filter', [])


def get_filter(service, filter_id: str) -> dict:
    """Fetch one Gmail filter by its API resource ID."""
    return service.users().settings().filters().get(
        userId='me',
        id=filter_id,
    ).execute()


def delete_filter(service, filter_id: str) -> None:
    """Delete one Gmail filter by its API resource ID."""
    service.users().settings().filters().delete(
        userId='me',
        id=filter_id,
    ).execute()


def list_messages(
    service,
    max_results: int = 20,
    label_ids: Optional[list[str]] = None,
    query: Optional[str] = None,
    page_info: Optional[dict] = None,
) -> list[dict]:
    """List messages with optional filters, newest first.

    When `page_info` is a dict, its "more" key is set to whether further
    messages match beyond this page.
    """
    kwargs = {
        'userId': 'me',
        'maxResults': max_results,
    }
    if label_ids:
        kwargs['labelIds'] = label_ids
    if query:
        kwargs['q'] = query

    results = service.users().messages().list(**kwargs).execute()
    messages = results.get('messages', [])
    if page_info is not None:
        page_info['more'] = bool(results.get('nextPageToken'))

    # Fetch basic metadata for each message
    detailed_messages = []
    for msg in messages:
        msg_data = service.users().messages().get(
            userId='me',
            id=msg['id'],
            format='metadata',
            metadataHeaders=['From', 'To', 'Subject', 'Date']
        ).execute()

        headers = {h['name']: h['value'] for h in msg_data.get('payload', {}).get('headers', [])}
        detailed_messages.append({
            'id': msg['id'],
            'threadId': msg_data.get('threadId'),
            'snippet': msg_data.get('snippet', ''),
            'from': headers.get('From', ''),
            'to': headers.get('To', ''),
            'subject': headers.get('Subject', ''),
            'date': headers.get('Date', ''),
            'labelIds': msg_data.get('labelIds', []),
        })

    return detailed_messages


def count_messages(service, query: str, max_results: int) -> int:
    """Count messages matching a query, up to max_results, without fetching them."""
    results = service.users().messages().list(
        userId='me',
        q=query,
        maxResults=max_results,
        fields='messages/id',
    ).execute()
    return len(results.get('messages', []))


def find_message(service, message_id: str) -> dict:
    """Fetch only a message's IDs and labels; raises HttpError 404 when absent."""
    return service.users().messages().get(
        userId='me',
        id=message_id,
        format='minimal',
    ).execute()


def get_message(service, message_id: str) -> dict:
    """Get full message content including body."""
    msg = service.users().messages().get(
        userId='me',
        id=message_id,
        format='full'
    ).execute()

    headers = {h['name']: h['value'] for h in msg.get('payload', {}).get('headers', [])}

    body = tidy_body(extract_body(msg.get('payload', {})))

    return {
        'id': msg['id'],
        'threadId': msg.get('threadId'),
        'from': headers.get('From', ''),
        'to': headers.get('To', ''),
        'cc': headers.get('Cc', ''),
        'bcc': headers.get('Bcc', ''),
        'subject': headers.get('Subject', ''),
        'date': headers.get('Date', ''),
        'message_id': headers.get('Message-ID', ''),
        'references': headers.get('References', ''),
        'in_reply_to': headers.get('In-Reply-To', ''),
        'reply_to': headers.get('Reply-To', ''),
        'labelIds': msg.get('labelIds', []),
        'body': body,
    }


def extract_body(payload: dict) -> str:
    """
    Recursively extract email body from MIME payload.
    Prefers plain text, falls back to stripped HTML.
    """
    mime_type = payload.get('mimeType', '')

    # Direct body data
    if 'body' in payload and payload['body'].get('data'):
        data = payload['body']['data']
        decoded = base64.urlsafe_b64decode(data).decode('utf-8', errors='replace')

        if mime_type == 'text/plain':
            return decoded
        elif mime_type == 'text/html':
            return strip_html(decoded)

    # Multipart - recurse into parts
    if 'parts' in payload:
        plain_text = None
        html_text = None

        for part in payload['parts']:
            part_mime = part.get('mimeType', '')

            if part_mime == 'text/plain':
                if 'body' in part and part['body'].get('data'):
                    data = part['body']['data']
                    plain_text = base64.urlsafe_b64decode(data).decode('utf-8', errors='replace')
            elif part_mime == 'text/html':
                if 'body' in part and part['body'].get('data'):
                    data = part['body']['data']
                    html_text = base64.urlsafe_b64decode(data).decode('utf-8', errors='replace')
            elif part_mime.startswith('multipart/'):
                # Recurse into nested multipart
                nested = extract_body(part)
                if nested:
                    return nested

        # Prefer plain text over HTML
        if plain_text:
            return plain_text
        if html_text:
            return strip_html(html_text)

    return ""


# Zero-width and filler characters that marketing mail pads previews with.
INVISIBLE_CHARS = re.compile(
    '[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e\u200b-\u200f'
    '\u202a-\u202e\u2060-\u2064\u3164\ufeff\uffa0]'
)


def tidy_body(text: str) -> str:
    """Drop invisible filler, trailing spaces and runs of blank lines from a body."""
    text = INVISIBLE_CHARS.sub('', text.replace('\r\n', '\n').replace('\r', '\n'))
    text = '\n'.join(line.rstrip() for line in text.split('\n'))
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def strip_html(html: str) -> str:
    """Strip HTML tags and decode entities for readable text."""
    # Remove style and script tags with content
    html = re.sub(r'<style[^>]*>.*?</style>', '', html, flags=re.DOTALL | re.IGNORECASE)
    html = re.sub(r'<script[^>]*>.*?</script>', '', html, flags=re.DOTALL | re.IGNORECASE)

    # Replace br and p tags with newlines
    html = re.sub(r'<br\s*/?>', '\n', html, flags=re.IGNORECASE)
    html = re.sub(r'</p>', '\n\n', html, flags=re.IGNORECASE)
    html = re.sub(r'</div>', '\n', html, flags=re.IGNORECASE)

    # Remove remaining tags
    html = re.sub(r'<[^>]+>', '', html)

    # Decode common HTML entities
    html = html.replace('&nbsp;', ' ')
    html = html.replace('&amp;', '&')
    html = html.replace('&lt;', '<')
    html = html.replace('&gt;', '>')
    html = html.replace('&quot;', '"')
    html = html.replace('&#39;', "'")

    # Clean up whitespace
    html = re.sub(r'\n\s*\n\s*\n+', '\n\n', html)
    html = re.sub(r'[ \t]+', ' ', html)

    return html.strip()


def create_message(
    to: str,
    subject: str,
    body: str,
    cc: Optional[str] = None,
    bcc: Optional[str] = None,
    thread_id: Optional[str] = None,
    in_reply_to: Optional[str] = None,
    references: Optional[str] = None,
) -> dict:
    """Create a message ready for sending."""
    message = MIMEMultipart('alternative')
    message['To'] = to
    message['Subject'] = subject

    if cc:
        message['Cc'] = cc
    if bcc:
        message['Bcc'] = bcc
    if in_reply_to:
        message['In-Reply-To'] = in_reply_to
    if references:
        message['References'] = references

    # Add plain text body
    text_part = MIMEText(body, 'plain')
    message.attach(text_part)

    # Encode the message
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode('utf-8')

    result = {'raw': raw}
    if thread_id:
        result['threadId'] = thread_id

    return result


def send_message(service, message: dict) -> dict:
    """Send an email message."""
    return service.users().messages().send(
        userId='me',
        body=message
    ).execute()


def create_draft(service, message: dict) -> dict:
    """Create a Gmail draft without sending it."""
    return service.users().drafts().create(
        userId='me',
        body={'message': message}
    ).execute()


def send_draft(service, draft_id: str) -> dict:
    """Send an existing Gmail draft by ID."""
    return service.users().drafts().send(
        userId='me',
        body={'id': draft_id}
    ).execute()


def get_draft(service, draft_id: str) -> dict:
    """Fetch only a draft's IDs; raises HttpError 404 when absent."""
    return service.users().drafts().get(
        userId='me',
        id=draft_id,
        format='minimal',
    ).execute()


def get_draft_preview(service, draft_id: str, body_chars: int = 500) -> dict:
    """What sending a draft would send: recipients, subject and the start of the body."""
    draft = service.users().drafts().get(userId='me', id=draft_id, format='full').execute()
    message = draft.get('message', {})
    payload = message.get('payload', {})
    headers = {h['name'].lower(): h['value'] for h in payload.get('headers', [])}
    body = tidy_body(extract_body(payload))
    if len(body) > body_chars:
        body = body[:body_chars].rstrip() + '...'
    return {
        'to': headers.get('to', ''),
        'cc': headers.get('cc', ''),
        'bcc': headers.get('bcc', ''),
        'subject': headers.get('subject', ''),
        'body_preview': body,
    }


def modify_labels(
    service,
    message_id: str,
    add_labels: Optional[list[str]] = None,
    remove_labels: Optional[list[str]] = None
) -> dict:
    """Add or remove labels from a message."""
    body = {}
    if add_labels:
        body['addLabelIds'] = add_labels
    if remove_labels:
        body['removeLabelIds'] = remove_labels

    return service.users().messages().modify(
        userId='me',
        id=message_id,
        body=body
    ).execute()


def trash_message(service, message_id: str) -> dict:
    """Move a message to trash."""
    return service.users().messages().trash(
        userId='me',
        id=message_id
    ).execute()


def untrash_message(service, message_id: str) -> dict:
    """Restore a message from trash."""
    return service.users().messages().untrash(
        userId='me',
        id=message_id
    ).execute()


def delete_message(service, message_id: str) -> dict:
    """Permanently delete a message (cannot be undone)."""
    return service.users().messages().delete(
        userId='me',
        id=message_id
    ).execute()


def get_thread_messages(service, thread_id: str) -> list[dict]:
    """Get all messages in a thread for building References header."""
    thread = service.users().threads().get(
        userId='me',
        id=thread_id,
        format='metadata',
        metadataHeaders=['Message-ID']
    ).execute()

    messages = []
    for msg in thread.get('messages', []):
        headers = {h['name']: h['value'] for h in msg.get('payload', {}).get('headers', [])}
        messages.append({
            'id': msg['id'],
            'message_id': headers.get('Message-ID', ''),
        })

    return messages


def _contact_summary(person: dict) -> dict:
    names = person.get('names', [])
    organizations = person.get('organizations', [])
    return {
        'name': names[0].get('displayName', '') if names else '',
        'emails': [item['value'] for item in person.get('emailAddresses', [])],
        'phones': [item['value'] for item in person.get('phoneNumbers', [])],
        'organization': organizations[0].get('name', '') if organizations else '',
    }


def search_contacts(
    account: Optional[str] = None,
    query: Optional[str] = None,
    max_results: int = 20,
) -> list[dict]:
    """Search an account's contacts, or list the most recently changed ones without a query."""
    creds = google_accounts.credentials(account, [CONTACTS_SCOPE])
    people = build('people', 'v1', credentials=creds, cache_discovery=False).people()
    if query:
        # Google asks for an empty search first so its contact index is warm.
        people.searchContacts(query='', readMask=_PERSON_FIELDS).execute()
        results = people.searchContacts(
            query=query, readMask=_PERSON_FIELDS, pageSize=min(max_results, 30)
        ).execute().get('results', [])
        found = [result['person'] for result in results]
    else:
        found = people.connections().list(
            resourceName='people/me',
            personFields=_PERSON_FIELDS,
            pageSize=max_results,
            sortOrder='LAST_MODIFIED_DESCENDING',
        ).execute().get('connections', [])
    return [_contact_summary(person) for person in found]


# Quick test when run directly
if __name__ == "__main__":
    print("Testing Gmail connection...")
    service = authenticate()
    print("Authenticated successfully")

    # List labels
    labels = get_labels(service)
    print(f"Found {len(labels)} labels")
    for label in labels[:5]:
        print(f"  - {label['name']}")

    # List recent messages
    messages = list_messages(service, max_results=3)
    print("\nRecent messages:")
    for msg in messages:
        print(f"  - {msg['subject'][:50]}...")
