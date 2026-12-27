"""Bind the connector tools to the optional official MCP SDK."""

from __future__ import annotations

import json
import sys
from typing import Annotated

import anyio
from mcp import types
from mcp.server import Server
from mcp.server.context import ServerRequestContext
from mcp.server.stdio import stdio_server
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
        fields = self.model_dump(exclude_unset=True, exclude={"product_key", "note"})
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


class BoundedInput(anyio.AsyncFile[str]):
    async def readline(self) -> str:
        data = await anyio.to_thread.run_sync(sys.stdin.buffer.readline, MAX_FRAME + 1, abandon_on_cancel=True)
        if len(data) > MAX_FRAME:
            # Close this client connection before sending an unbounded frame to the JSON parser.
            return ""
        return data.decode("utf-8", errors="replace")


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
        try:
            model = TOOLS.get(params.name)
            if model is None:
                raise ValueError("Unknown connector tool.")
            args = model.model_validate(params.arguments if params.arguments is not None else {})
            result = args.run(connector)
        except ValidationError:
            return _result("Invalid tool arguments.", error=True)
        except OSError:
            return _result("The exchange is unavailable. Check the till's agent settings.", error=True)
        except (ValueError, TypeError) as error:
            return _result(str(error), error=True)
        return _result(json.dumps(result))

    server: Server[object] = Server("Not Another POS", on_list_tools=list_tools, on_call_tool=call_tool)

    async def run() -> None:
        async with stdio_server(stdin=BoundedInput(sys.stdin)) as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(run)


def _result(text: str, *, error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=error)
