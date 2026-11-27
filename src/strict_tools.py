"""FastMCP that refuses unknown tool arguments instead of silently dropping them.

FastMCP validates declared arguments and discards the rest, so a call with a
guessed name (`path` for `file_id`) runs as if the argument were never sent and
fails with a misleading error. This server rejects such a call up front and
names the argument the caller meant.

This file is kept identical in drive-mcp, gmail-mcp and gcal-mcp.
"""

import difflib
import json
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError


def unknown_argument_error(
    tool: str,
    unknown: list[str],
    valid: list[str],
    synonyms: dict[str, tuple[str, ...]],
    *,
    hints: dict[str, str] | None = None,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Error envelope for arguments a tool does not declare.

    A guessed name is answered from `synonyms`, then from `hints` (a sentence
    for a name that maps to no single argument), then by spelling. When every
    unknown name has a real one, the corrected call is suggested.
    """
    hints = hints or {}
    corrections = {}
    renamed: dict[str, str] = {}
    for name in unknown:
        meant = next((option for option in synonyms.get(name, ()) if option in valid), None)
        if meant is None and name in hints:
            corrections[name] = hints[name]
            continue
        if meant is None:
            close = difflib.get_close_matches(name, valid, n=1, cutoff=0.6)
            meant = close[0] if close else None
        if meant:
            renamed[name] = meant
        corrections[name] = f"Use `{meant}`." if meant else "Not an argument of this tool."
    suggested = []
    targets = list(renamed.values())
    if (
        arguments is not None
        and len(renamed) == len(unknown)
        and len(set(targets)) == len(targets)
        and not any(target in arguments for target in targets)
    ):
        corrected = {renamed.get(key, key): value for key, value in arguments.items()}
        suggested.append({"name": tool, "args": corrected})
    return {
        "status": "error",
        "error_class": "UnknownArgument",
        "message": (
            f"{tool} does not take {', '.join(unknown)}. "
            f"Valid arguments: {', '.join(valid) or 'none'}."
        ),
        "names_correction": corrections,
        "suggested_tool_calls": suggested,
    }


class StrictFastMCP(FastMCP):
    """FastMCP whose tools reject undeclared arguments.

    `synonyms` maps a commonly guessed argument name to the real names it may
    stand for, in order of preference; the first one the called tool declares
    is offered as the correction. `hints` maps a guessed name that stands for
    no single argument to a sentence saying what to do instead.
    `argument_descriptions` gives the schema description of an argument that
    many tools share (such as `account`), wherever a tool declares none.
    """

    def __init__(
        self,
        *args: Any,
        synonyms: dict[str, tuple[str, ...]] | None = None,
        hints: dict[str, str] | None = None,
        argument_descriptions: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._synonyms = synonyms or {}
        self._hints = hints or {}
        self._argument_descriptions = argument_descriptions or {}

    def add_tool(self, fn: Any, name: str | None = None, *args: Any, **kwargs: Any) -> None:
        super().add_tool(fn, name, *args, **kwargs)
        tool = self._tool_manager.get_tool(name or fn.__name__)
        properties = tool.parameters.get("properties", {}) if tool else {}
        for argument, description in self._argument_descriptions.items():
            if argument in properties:
                properties[argument].setdefault("description", description)

    async def call_tool(self, name: str, arguments: dict[str, Any]):
        tool = self._tool_manager.get_tool(name)
        if tool is not None:
            valid = list(tool.parameters.get("properties", {}))
            unknown = [key for key in arguments if key not in valid]
            if unknown:
                raise ToolError(
                    json.dumps(
                        unknown_argument_error(
                            name,
                            unknown,
                            valid,
                            self._synonyms,
                            hints=self._hints,
                            arguments=arguments,
                        ),
                        indent=2,
                    )
                )
        return await super().call_tool(name, arguments)
