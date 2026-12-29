"""Standalone, read-only MCP interface to XREDS."""

import argparse
import json
import os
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

from client import DEFAULT_BASE_URL, Coordinates, XredsClient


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
    async def get_point_series(
        dataset_id: str,
        variables: Annotated[list[str], Field(description="Native variable IDs from find_variables.", min_length=1)],
        location: Annotated[str | Coordinates, Field(description="A NOAA CO-OPS station ID string or a {lat, lon} object.")],
        start: Annotated[str, Field(description="Inclusive start timestamp in ISO 8601 with UTC offset.")],
        end: Annotated[str, Field(description="Inclusive end timestamp in ISO 8601 with UTC offset.")],
        depth: Annotated[float | None, Field(
            description="WMS elevation in native vertical units, such as negative sigma for SSCOFS temperature."
        )] = None,
    ) -> dict[str, Any]:
        """Retrieve a point time series. An empty response has status 'empty'."""
        return await to_thread.run_sync(client.get_point_series, dataset_id, variables, location, start, end, depth)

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
            base_url=os.environ.get("XREDS_BASE_URL", DEFAULT_BASE_URL),
            datum_field=os.environ.get("XREDS_MCP_DATUM_FIELD", "vertical_datum"),
            station_points=station_points,
        )
        create_server(client, host=args.host, port=args.port).run(transport=args.transport)


if __name__ == "__main__":
    main()
