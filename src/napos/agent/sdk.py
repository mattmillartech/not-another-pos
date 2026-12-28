"""Bind the connector tools to the optional official MCP SDK."""

from __future__ import annotations

import json
import re
import sys
from contextlib import suppress
from typing import Annotated

import anyio
from anyio.abc import ObjectSendStream
from mcp import types
from mcp.server import Server
from mcp.server.context import ServerRequestContext
from mcp.server.stdio import stdio_server
from mcp.shared.message import SessionMessage
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.json_schema import SkipJsonSchema

from .protocol import MAX_BASE64, MAX_CATEGORY, MAX_KEY, MAX_NAME, MAX_NOTE, MAX_PROPOSAL, MAX_UNIT, TOKEN_LENGTH
from .server import Connector

ProductKey = Annotated[str, Field(min_length=1, max_length=MAX_KEY)]
Note = Annotated[str, Field(max_length=MAX_NOTE)]
Name = Annotated[str, Field(max_length=MAX_NAME)]
Category = Annotated[str, Field(max_length=MAX_CATEGORY)]
Unit = Annotated[str, Field(max_length=MAX_UNIT)]
Image = Annotated[str, Field(max_length=MAX_BASE64)]
RequestId = Annotated[str, Field(min_length=TOKEN_LENGTH, max_length=TOKEN_LENGTH)]
MAX_FRAME = MAX_PROPOSAL + 8192  # proposal payload plus the JSON-RPC envelope


class Arguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    def run(self, connector: Connector) -> object:
        raise NotImplementedError


class GetRequest(Arguments):
    """Read the current picture request and its product keys."""

    def run(self, connector: Connector) -> object:
        return connector.get_request()


class ListProducts(Arguments):
    """Read the catalogue. Optionally show only products without a picture."""

    missing_picture_only: bool = False

    def run(self, connector: Connector) -> object:
        return connector.list_products(self.missing_picture_only)


class ProposePicture(Arguments):
    """Submit a JPEG, PNG or WebP as plain base64 for a product in the open request."""

    product_key: ProductKey
    image_base64: Image
    request_id: RequestId
    note: Note = ""

    def run(self, connector: Connector) -> object:
        return connector.propose(
            "picture", self.product_key, self.note, {"image_base64": self.image_base64}, request_id=self.request_id
        )


class ProposeChange(Arguments):
    """Propose one or more changes to an existing product."""

    product_key: ProductKey
    name: Name | SkipJsonSchema[None] = None
    price_cents: int | SkipJsonSchema[None] = None
    category: Category | SkipJsonSchema[None] = None
    hidden: bool | SkipJsonSchema[None] = None
    note: Note = ""

    def run(self, connector: Connector) -> object:
        fields = self.model_dump(exclude_unset=True, exclude_none=True, exclude={"product_key", "note"})
        return connector.propose("change", self.product_key, self.note, fields)


class ProposeProduct(Arguments):
    """Suggest a new product. Give a unit only for products sold by weight."""

    name: Name
    price_cents: int
    category: Category
    weighed: bool = False
    unit: Unit = ""
    note: Note = ""

    def run(self, connector: Connector) -> object:
        return connector.propose("product", "", self.note, self.model_dump(exclude={"note"}))


class ListProposals(Arguments):
    """Read pending proposals and recent approval or rejection decisions."""

    def run(self, connector: Connector) -> object:
        return connector.list_proposals()


TOOLS: dict[str, type[Arguments]] = {
    "get_request": GetRequest,
    "list_products": ListProducts,
    "propose_picture": ProposePicture,
    "propose_change": ProposeChange,
    "propose_product": ProposeProduct,
    "list_proposals": ListProposals,
}


# The id of a frame too large to parse. JSON-RPC clients put it before the parameters or after
# them, so only those two ends are read, past other text members. An "id" inside the
# parameters cannot match: more than one closing brace or other values separate it from the end.
_TEXT_MEMBER = rb'"(?:jsonrpc|method)"\s*:\s*"[^"\\]*"'
_ID = rb'"id"\s*:\s*(-?\d{1,18}|"[^"\\]{0,128}")'
_ID_FIRST = re.compile(rb"\s*\{\s*(?:" + _TEXT_MEMBER + rb"\s*,\s*)*" + _ID + rb"\s*[,}]")
_ID_LAST = re.compile(rb",\s*" + _ID + rb"\s*(?:,\s*" + _TEXT_MEMBER + rb"\s*)*\}\s*\Z")
_CHUNK = 65536  # how much of an oversized frame is held while the rest of it is discarded
_TAIL = 512  # enough for an id and the text members after it


class BoundedInput(anyio.AsyncFile[str]):
    replies: ObjectSendStream[SessionMessage]  # where the transport takes outgoing messages

    async def readline(self) -> str:
        while True:
            data = await self._read(MAX_FRAME + 1)
            if len(data) <= MAX_FRAME:
                return data.decode("utf-8", errors="replace")
            # Never hand an unbounded frame to the JSON parser: discard it and say so.
            tail, rest = data[-_TAIL:], data
            while rest and not rest.endswith(b"\n"):
                rest = await self._read(_CHUNK)
                tail = (tail + rest)[-_TAIL:]
            await self._refuse(data[:_TAIL], tail)

    async def _read(self, limit: int) -> bytes:
        return await anyio.to_thread.run_sync(sys.stdin.buffer.readline, limit, abandon_on_cancel=True)

    async def _refuse(self, head: bytes, tail: bytes) -> None:
        found = _ID_FIRST.match(head) or _ID_LAST.search(tail)
        request_id: types.RequestId | None = None
        if found:
            with suppress(ValueError):
                request_id = json.loads(found[1])
        error = types.ErrorData(code=types.INVALID_REQUEST, message="Request exceeds the size limit.")
        with suppress(anyio.ClosedResourceError, anyio.BrokenResourceError):  # keep reading
            await self.replies.send(SessionMessage(types.JSONRPCError(jsonrpc="2.0", id=request_id, error=error)))


_MAX_VALIDATION_ERRORS = 5
_MAX_VALIDATION_CHARS = 500
_MAX_LOC_PART = 64


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return f"{text[: limit - 3]}..."


def _format_validation_error(error: ValidationError) -> str:
    details = error.errors(include_url=False, include_context=False, include_input=False)
    if not details:
        return "Invalid tool arguments."
    parts: list[str] = []
    for item in details[:_MAX_VALIDATION_ERRORS]:
        path = ".".join(_truncate(str(segment), _MAX_LOC_PART) for segment in item["loc"]) or "arguments"
        parts.append(f"{path}: {item['msg']} ({item['type']})")
    remaining = len(details) - _MAX_VALIDATION_ERRORS
    if remaining > 0:
        parts.append(f"... (+{remaining} more)")
    return _truncate(f"Invalid tool arguments: {'; '.join(parts)}", _MAX_VALIDATION_CHARS)


async def _call_tool(connector: Connector, params: types.CallToolRequestParams) -> types.CallToolResult:
    try:
        model = TOOLS.get(params.name)
        if model is None:
            raise ValueError("Unknown connector tool.")
        args = model.model_validate(params.arguments if params.arguments is not None else {})
        result = await anyio.to_thread.run_sync(args.run, connector)
    except ValidationError as error:
        return _result(_format_validation_error(error), error=True)
    except OSError:
        return _result("The exchange is unavailable. Check the till's agent settings.", error=True)
    except (ValueError, TypeError) as error:
        return _result(str(error), error=True)
    return _result(json.dumps(result))


def serve(connector: Connector) -> None:
    async def list_tools(
        context: ServerRequestContext[object],
        params: types.PaginatedRequestParams | None,
    ) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(name=name, description=model.__doc__, input_schema=model.model_json_schema())
                for name, model in TOOLS.items()
            ]
        )

    async def call_tool(
        context: ServerRequestContext[object], params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        return await _call_tool(connector, params)

    server: Server[object] = Server("Not Another POS", on_list_tools=list_tools, on_call_tool=call_tool)

    async def run() -> None:
        stdin = BoundedInput(sys.stdin)
        async with stdio_server(stdin=stdin) as (read, write):
            stdin.replies = write
            await server.run(read, write, server.create_initialization_options())

    anyio.run(run)


def _result(text: str, *, error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=error)
