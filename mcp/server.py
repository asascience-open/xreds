"""Standalone, read-only MCP interface to XREDS."""

import argparse
import json
import os
from functools import partial
from pathlib import Path
from typing import Annotated, Any

import httpx
from anyio import to_thread
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field, TypeAdapter
from starlette.requests import Request
from starlette.responses import JSONResponse

from client import DEFAULT_BASE_URL, XredsClient
from selection import Coordinates, RelativeWindow, Vertical


Location = Annotated[str | Coordinates, Field(description="A NOAA CO-OPS station ID string or a {lat, lon} object.")]
Start = Annotated[str | None, Field(description="Inclusive ISO 8601 start with UTC offset. Omit for relative_window.")]
End = Annotated[str | None, Field(description="Inclusive ISO 8601 end with UTC offset. Omit for relative_window.")]
Depth = Annotated[float | None, Field(description="WMS elevation in native units. Omit for vertical='surface'.")]


def create_server(client: XredsClient, host: str = "127.0.0.1", port: int = 8091) -> FastMCP:
    allowed_hosts = ["localhost", "127.0.0.1", "[::1]"]
    security = TransportSecuritySettings(
        allowed_hosts=[*allowed_hosts, *(f"{name}:*" for name in allowed_hosts),
                       *env_list("XREDS_MCP_ALLOWED_HOSTS")],
        allowed_origins=env_list("XREDS_MCP_ALLOWED_ORIGINS"),
    )
    server = FastMCP(
        "XREDS", host=host, port=port, streamable_http_path="/mcp",
        stateless_http=True, json_response=True, transport_security=security,
        instructions=(
            "For model point-series requests, use the xreds-point-series skill when available. "
            "Use find_datasets to screen model layers by metadata, then get_point_series "
            "to verify and retrieve samples. Report unknown coverage when the backend cannot establish a cause."
        ),
    )
    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=True)

    @server.custom_route("/healthz", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    @server.tool(annotations=read_only)
    async def find_variables(query: str, dataset_id: str | None = None) -> dict[str, Any]:
        """Find ranked model variables from a description, CF standard name, or native ID.

        An explicit datum qualifier such as "water level in MLLW" requires a
        matching datum attribute. Use dataset_id to limit discovery to one dataset.
        """
        return await to_thread.run_sync(client.find_variables, query, dataset_id)

    @server.tool(annotations=read_only)
    async def find_datasets(
        query: str,
        location: Location,
        start: Start = None,
        end: End = None,
        depth: Depth = None,
        vertical: Vertical | None = None,
        datum: str | None = None,
        relative_window: RelativeWindow | None = None,
        dataset_id: str | None = None,
    ) -> dict[str, Any]:
        """Find model layers for a variable, point, and window. Supply start/end or relative_window.

        Results include advertised time ranges, vertical options, and known coverage exclusions.
        Use get_point_series to verify samples, dataset_id to restrict discovery, and datum to
        require an explicit datum match.
        """
        return await to_thread.run_sync(partial(
            client.find_datasets, query, location, start, end, depth, vertical=vertical,
            datum=datum, relative_window=relative_window, dataset_id=dataset_id,
        ))

    @server.tool(annotations=read_only)
    async def get_point_series(
        dataset_id: str,
        variables: Annotated[list[str], Field(description="Native variable IDs from find_datasets or find_variables.", min_length=1)],
        location: Location,
        start: Start = None,
        end: End = None,
        depth: Depth = None,
        vertical: Vertical | None = None,
        relative_window: RelativeWindow | None = None,
    ) -> dict[str, Any]:
        """Retrieve a point series with resolved and returned UTC ranges and empty/partial coverage reasons.

        Results include the resolved time anchor and model timestamps later than the request's UTC time.
        Supply start/end or relative_window. Select vertical='surface' or numeric depth in native units.
        """
        return await to_thread.run_sync(partial(
            client.get_point_series, dataset_id, variables, location, start, end, depth,
            vertical=vertical, relative_window=relative_window,
        ))

    return server


def env_list(name: str) -> list[str]:
    return [value.strip() for value in os.environ.get(name, "").split(",") if value.strip()]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind address")
    parser.add_argument("--port", default=8091, type=int, help="HTTP port")
    args = parser.parse_args()

    mapping_path = os.environ.get("XREDS_MCP_STATION_MAP")
    station_points = None
    if mapping_path:
        adapter = TypeAdapter(dict[str, dict[str, Coordinates]])
        station_points = adapter.validate_python(json.loads(Path(mapping_path).read_text(encoding="utf-8")))
    with httpx.Client(timeout=60) as http:
        client = XredsClient(
            http,
            base_url=(
                os.environ.get("XREDS_BASE_URL")
                or os.environ.get("XREDS_DEFAULT_BASE_URL")
                or DEFAULT_BASE_URL
            ),
            datum_field=os.environ.get("XREDS_MCP_DATUM_FIELD", "vertical_datum"),
            station_points=station_points,
        )
        create_server(client, host=args.host, port=args.port).run(transport=args.transport)


if __name__ == "__main__":
    main()
