import asyncio
import json

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from src.strict_tools import StrictFastMCP


def _server() -> StrictFastMCP:
    mcp = StrictFastMCP(
        "test",
        synonyms={"path": ("folder_id", "file_id")},
        hints={"max_char_count": "Shorten the text yourself."},
        argument_descriptions={"account": "Account email."},
    )

    @mcp.tool()
    def read(file_id: str | None = None, max_chars: int = 10, account: str | None = None) -> str:
        """Read a file."""
        return f"read {file_id}"

    return mcp


def test_guessed_argument_is_refused_and_the_real_one_named():
    with pytest.raises(ToolError) as raised:
        asyncio.run(_server().call_tool("read", {"path": "abc", "max_char": 5}))

    error = json.loads(str(raised.value))
    assert error["error_class"] == "UnknownArgument"
    assert "Valid arguments: file_id, max_chars, account" in error["message"]
    assert error["names_correction"] == {"path": "Use `file_id`.", "max_char": "Use `max_chars`."}
    assert error["suggested_tool_calls"] == [
        {"name": "read", "args": {"file_id": "abc", "max_chars": 5}}
    ]


def test_hint_answers_a_guess_that_is_no_single_argument_and_no_call_is_suggested():
    with pytest.raises(ToolError) as raised:
        asyncio.run(_server().call_tool("read", {"file_id": "abc", "max_char_count": 5}))

    error = json.loads(str(raised.value))
    assert error["names_correction"] == {"max_char_count": "Shorten the text yourself."}
    assert error["suggested_tool_calls"] == []


def test_no_corrected_call_when_the_real_argument_was_also_sent():
    with pytest.raises(ToolError) as raised:
        asyncio.run(_server().call_tool("read", {"file_id": "abc", "path": "xyz"}))

    assert json.loads(str(raised.value))["suggested_tool_calls"] == []


def test_shared_argument_description_reaches_the_tool_schema():
    (tool,) = asyncio.run(_server().list_tools())

    assert tool.inputSchema["properties"]["account"]["description"] == "Account email."
    assert "description" not in tool.inputSchema["properties"]["file_id"]


def test_declared_arguments_still_run():
    result = asyncio.run(_server().call_tool("read", {"file_id": "abc"}))

    assert "read abc" in json.dumps(result, default=str)
