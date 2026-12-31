import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch

import httpx
from mcp.types import LATEST_PROTOCOL_VERSION

from client import DEFAULT_BASE_URL, XredsClient
from server import create_server, main


class BackendConfigurationTests(unittest.TestCase):
    def test_explicit_url_overrides_distribution_and_standalone_defaults(self):
        local_url = "http://xreds-service:8090"
        remote_url = "https://nextgen-dev.ioos.us/xreds"
        for env, expected in (
            ({}, DEFAULT_BASE_URL),
            ({"XREDS_DEFAULT_BASE_URL": local_url, "XREDS_BASE_URL": ""}, local_url),
            ({"XREDS_DEFAULT_BASE_URL": local_url, "XREDS_BASE_URL": remote_url}, remote_url),
        ):
            with self.subTest(env=env), patch.dict("os.environ", env, clear=True), patch(
                "sys.argv", ["server.py", "--transport", "streamable-http"],
            ), patch("server.create_server") as factory:
                main()
                self.assertEqual(factory.call_args.args[0].base_url, expected)


class StreamableHttpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        def handle(request):
            if request.url.path == "/datasets/example/wms/":
                self.assertEqual(request.url.params["request"], "GetMetadata")
                return httpx.Response(200, json={"layerName": "local", "elevation": None, "timesteps": []})
            self.assertEqual(request.url.path, "/datasets/example/dict")
            return httpx.Response(200, json={"data_vars": {
                "local": {"dims": ["time"], "attrs": {"long_name": "Harbor anomaly"}},
            }})

        outbound = self.enterContext(httpx.Client(transport=httpx.MockTransport(handle)))
        with patch.dict("os.environ", {
            "XREDS_MCP_ALLOWED_HOSTS": "mcp.example.test",
            "XREDS_MCP_ALLOWED_ORIGINS": "https://mcp.example.test",
        }):
            server = create_server(XredsClient(outbound, "https://xreds.example.test"), host="0.0.0.0")
        self.app = server.streamable_http_app()
        self.headers = {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": LATEST_PROTOCOL_VERSION,
        }

    @asynccontextmanager
    async def session(self):
        async with self.app.router.lifespan_context(self.app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://localhost",
        ) as http:
            yield http

    async def rpc(self, http, method, params=None, headers=None):
        message = {"jsonrpc": "2.0", "id": 1, "method": method}
        if params is not None:
            message["params"] = params
        return await http.post("/mcp", json=message, headers=self.headers | (headers or {}))

    async def test_stateless_initialize_and_tool_call(self):
        async with self.session() as http:
            initialize = await self.rpc(http, "initialize", {
                "protocolVersion": LATEST_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            })
            self.assertEqual(initialize.status_code, 200, initialize.text)
            session = initialize.json()["result"]
            self.assertEqual(session["serverInfo"]["name"], "XREDS")
            self.assertIn("xreds-point-series", session["instructions"])
            self.assertNotIn("mcp-session-id", initialize.headers)

            tools = (await self.rpc(http, "tools/list")).json()["result"]["tools"]
            self.assertCountEqual([tool["name"] for tool in tools], ["find_datasets", "find_variables", "get_point_series"])
            result = await self.rpc(http, "tools/call", {
                "name": "find_variables",
                "arguments": {"query": "harbor anomaly", "dataset_id": "example"},
            })
            self.assertEqual(result.status_code, 200, result.text)
            matches = result.json()["result"]["structuredContent"]["matches"]
            self.assertEqual([match["variable_id"] for match in matches], ["local"])

            discovery = await self.rpc(http, "tools/call", {
                "name": "find_datasets",
                "arguments": {"query": "local", "dataset_id": "example", "location": {"lat": 0, "lon": 0},
                              "start": "2026-12-28T12:00:00Z", "end": "2026-12-28T14:00:00Z", "vertical": "surface"},
            })
            self.assertEqual(discovery.status_code, 200, discovery.text)
            candidates = discovery.json()["result"]["structuredContent"]["candidates"]
            self.assertEqual(candidates[0]["variables"][0]["reason"], "no_samples_in_window")

    async def test_health_and_transport_allowlist(self):
        async with self.session() as http:
            self.assertEqual((await http.get("/healthz")).json(), {"status": "ok"})
            self.assertEqual((await self.rpc(http, "tools/list", headers={"Host": "untrusted.test"})).status_code, 421)
            self.assertEqual((await self.rpc(http, "tools/list", headers={"Origin": "https://untrusted.test"})).status_code, 403)
            allowed = await self.rpc(http, "tools/list", headers={
                "Host": "mcp.example.test", "Origin": "https://mcp.example.test",
            })
            self.assertEqual(allowed.status_code, 200, allowed.text)
