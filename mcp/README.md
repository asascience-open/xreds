# XREDS MCP server

The standalone server exposes three read-only MCP tools over stdio and Streamable HTTP. It uses the XREDS API and the IOOS Standard Knowledge Python library. The upstream API must expose the dataset listing, Xarray dictionary metadata, and WMS point-series routes. Discovery uses WMS layer details and the XREDS time-range endpoint when available. [Live API docs](https://cloud.data.ioos.us/xreds/docs) · [OpenAPI schema](https://cloud.data.ioos.us/xreds/xreds.json) · [IOOS Standard Knowledge](https://github.com/ioos/standard_knowledge/)

The server uses the first nonempty backend setting in this order.

1. `XREDS_BASE_URL` overrides the backend for a specific deployment. Use the full API root, including any ingress prefix such as `/xreds`.
2. `XREDS_DEFAULT_BASE_URL` supplies the distribution's default. The Kubernetes manifests use `http://xreds-service:8090` and Docker Compose uses `http://xreds:8090`.
3. Standalone launches fall back to `https://cloud.data.ioos.us/xreds`.

## Launch over stdio

From the `mcp/` directory, use Python 3.12 or newer and a separate virtual environment.

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python server.py
```

Most stdio clients launch the process themselves. Replace both paths with the absolute path to this checkout. The example uses an XREDS process running locally on port 8090. Omit `env` to use the standalone backend default.

```json
{
  "mcpServers": {
    "xreds": {
      "command": "/absolute/path/to/xreds/mcp/.venv/bin/python",
      "args": ["/absolute/path/to/xreds/mcp/server.py"],
      "env": {
        "XREDS_BASE_URL": "http://127.0.0.1:8090"
      }
    }
  }
}
```

## Launch over Streamable HTTP

From the `mcp/` directory with the dependencies above installed, start on loopback.

```sh
.venv/bin/python server.py --transport streamable-http
```

Point a Streamable HTTP client at `http://127.0.0.1:8091/mcp`. `GET /healthz` checks that the server is up. The MCP endpoint is stateless and returns JSON responses, so replicas can serve requests without session affinity. Use `--host` and `--port` to change the listener.

For a centrally hosted instance, use the HTTPS URL from your ingress. Clients that accept an `mcpServers` HTTP entry can use this shape, with authentication configured for your ingress.

```json
{
  "mcpServers": {
    "xreds": {
      "type": "http",
      "url": "https://mcp.example.org/mcp"
    }
  }
}
```

### Container

From the repository root, build and smoke-test the image locally. The image starts in Streamable HTTP mode and listens on port 8091 as a non-root user.

```sh
docker build -t xreds-mcp:local mcp
docker run --rm -p 127.0.0.1:8091:8091 xreds-mcp:local
# In another terminal
curl -fsS http://127.0.0.1:8091/healthz
```

To run MCP with its local XREDS backend, use the root Compose file.

```sh
docker compose --profile mcp up --build -d
```

To use a remote backend with that Compose setup, set `XREDS_BASE_URL` in the shell or the root `.env` file. For `docker run`, pass it with `-e XREDS_BASE_URL` after exporting it.

### Kubernetes

The manifests in [`k8s/`](k8s/) create the `xreds-mcp` Deployment and `xreds-mcp-service` ClusterIP Service. From the repository root, replace the image, namespace, and host below. Authenticate to your registry and select the desired Kubernetes context before running these commands. Use a unique tag or digest for each release.

```sh
mcp_image=registry.example.org/xreds-mcp:release-tag
mcp_namespace=default
mcp_host=mcp.example.org
docker build -t "$mcp_image" mcp
docker push "$mcp_image"

kubectl -n "$mcp_namespace" create configmap xreds-mcp-config \
  --from-literal=XREDS_MCP_ALLOWED_HOSTS="$mcp_host" \
  --dry-run=client -o yaml | kubectl -n "$mcp_namespace" apply -f -
kubectl -n "$mcp_namespace" apply -f mcp/k8s/service.yaml
kubectl set image --local -f mcp/k8s/deployment.yaml xreds-mcp="$mcp_image" -o yaml \
  | kubectl -n "$mcp_namespace" apply -f -
kubectl -n "$mcp_namespace" rollout status deployment/xreds-mcp
```

When MCP and XREDS run in the same namespace, including on `nextgen-dev.ioos.us`, the MCP pod uses the `xreds-service` ClusterIP directly. The MCP ingress hostname can be configured independently of the backend. If XREDS runs elsewhere, set `XREDS_BASE_URL` in `xreds-mcp-config` to a reachable API root, for example `https://nextgen-dev.ioos.us/xreds` when that ingress serves XREDS. The ConfigMap also accepts `XREDS_MCP_DATUM_FIELD`. For a station map, mount the JSON file and set `XREDS_MCP_STATION_MAP` to its mounted path. Restart the Deployment after changing its environment ConfigMap. If you deploy with Kustomize, use `mcp/k8s` as a base and set the `xreds-mcp` image in your overlay.

Test the service before wiring up ingress. Connect an MCP client to `http://127.0.0.1:8091/mcp` through this port forward.

```sh
kubectl -n "$mcp_namespace" port-forward service/xreds-mcp-service 8091:8091
```

In your ingress repository, route your public MCP URL to `xreds-mcp-service:8091` in the Deployment's namespace. Forward the request to `/mcp` on the backend and preserve its headers. Terminate TLS and enforce your client authentication at ingress. Keep `/healthz` available to Kubernetes probes inside the cluster.

The MCP transport validates the `Host` and, when present, `Origin` headers. Set `XREDS_MCP_ALLOWED_HOSTS` to the comma-separated Host values the application will receive. Loopback hosts are already allowed for local clients and port forwards. If a client sends an `Origin` header, add the exact trusted origin, including scheme, to `XREDS_MCP_ALLOWED_ORIGINS`. These allowlists validate request headers. Client authentication is handled by ingress.

## Distribute the MCP connection and skill

Deploy the MCP server using the Kubernetes steps above or your own HTTPS ingress. Use the full URL for the MCP protocol route when packaging the plugin. The MCP ingress URL is the address clients connect to, while `XREDS_BASE_URL` is the upstream data API the MCP server queries.

From the repository root, replace the example URL with your live MCP endpoint and build the plugin ZIP. The packager copies the repository's current `xreds-point-series` skill into the archive alongside the remote connection configuration.

```sh
python3 mcp/package_plugin.py --url https://mcp.example.org/mcp --version 0.1.0
```

The default output is `dist/xreds-mcp.zip`. For an ingress that uses OAuth, add `--auth-file path/to/public-auth.json`. Pass the public `auth` object described in the packaging guide, including the authorization URL, token URL, and client mode. Add any client secret through the plugin portal. The default package declares `auth.type: none` for endpoints that accept anonymous requests. [MCP authentication configuration](https://developers.openai.com/plugins/build/plugins#configure-mcp-authentication)

Upload the ZIP through [OpenAI Platform Plugins](https://platform.openai.com/plugins) to create a draft. Connect and verify the deployed MCP endpoint in the draft, then install the plugin to make both the connection and the skill available to agents. For directory distribution, complete review and publish from the portal. [Plugin upload and review](https://developers.openai.com/plugins/deploy/submission)

The MCP server also names the skill in its initialization instructions. Clients configured with the URL alone can use the tools and this workflow hint. Installing the plugin gives them the skill itself. Rebuild the ZIP with an updated version when you release a changed skill or MCP URL.

## Discover variables

Call `find_variables` with these arguments. Omit `dataset_id` to search the catalog. A catalog search lists datasets whose metadata could not be read in `unavailable_datasets`.

```json
{
  "query": "water level in MLLW",
  "dataset_id": "sscofs_zarr3"
}
```

Results include dataset and native variable IDs, CF standard name, long name, units, dimensions, datum, and a ranking score. Use the native `variable_id` in retrieval calls. Standard Knowledge expands human terms, while exact native IDs and local long names can rank independently of the vocabulary. Free-text vocabulary matches are used when stronger matches are absent. Datum qualifiers are matched against explicit variable metadata. The server checks `vertical_datum` then falls back to the current `datum` attribute. Set `XREDS_MCP_DATUM_FIELD` to choose a different preferred field name.

## Find datasets for a point and time window

Use `find_datasets` to match a variable query against the catalog and check candidate datasets. `location` accepts a NOAA CO-OPS station ID string or a `{lat, lon}` object. Pass `start` and `end` or `relative_window`. You can restrict the search with `dataset_id`, require an explicit `datum`, or check a vertical selection with `vertical: "surface"` or a numeric `depth` in the model's native units.

Dataset discovery checks advertised geographic bounds before suppressing weaker vocabulary matches. For generic sea-water temperature queries, a potential-temperature layer can appear with `match_type: "related_standard_name"` and its original `standard_name` of `sea_water_potential_temperature`.

Each candidate lists native `variable_ids` with per-variable `available_time_range`, its metadata source, `requested_time_range`, `vertical_selections`, and `coverage_status`. Check `unavailable_metadata` and `metadata_error` on the variable and `unavailable_datasets` on the search result. A dataset-level time range provides the model's time bounds when layer timestamps are unavailable. Its availability at an individual point remains unknown until sampled.

Discovery uses advertised bounds, time, and vertical metadata. `uncovered` gives a known reason such as `out_of_domain`, `no_samples_in_window`, or `unsupported_vertical`. `unknown` means point coverage remains unverified, including when the location is within the advertised bounds. Candidates with at least one viable or unverified layer appear before datasets ruled out by metadata. Use `get_point_series` to verify samples for viable candidates.

## Retrieve a point series

Call `get_point_series` with these arguments. The example records the verified window. SSCOFS has a rolling archive, so check the live time range before reusing the example.

```sh
curl -fsS https://cloud.data.ioos.us/xreds/datasets/sscofs_zarr3/subset_support/time_range
```

```json
{
  "dataset_id": "sscofs_zarr3",
  "variables": ["zeta", "zeta_mllw"],
  "location": {"lat": 47.61, "lon": -122.36},
  "start": "2026-12-28T12:00:00Z",
  "end": "2026-12-28T14:00:00Z"
}
```

Use ISO 8601 timestamps with a UTC offset. The result reports `requested_time_range` and `returned_time_range` in UTC. The returned range is `null` when there are no timestamps. Each variable's `values` array aligns with the shared `timestamps` array. Source timestamps and null values are preserved for samples within the inclusive request.

An empty result has `status: "empty"`. The `reason` is `out_of_domain` if WMS reports it or the point is outside the advertised layer bounds. It is `no_samples_in_window` when the advertised model times rule out samples. Use `unknown` when the backend cannot distinguish the cause. `status: "partial"` and `reason: "partial_coverage"` indicate a window extending outside advertised time bounds, missing advertised timestamps, null values, or a partial result reported by WMS. Successful results without evidence of missing coverage have `status: "ok"` and a `null` reason. Unsupported selections, malformed CoverageJSON, and HTTP failures produce MCP tool errors. Run or publication metadata is included when exposed. Dataset-wide metadata applies to the dataset snapshot as a whole.

Both tools accept `"relative_window": {"hours": 24, "end_at": "now"}` for the 24 hours ending at the current UTC time. Use `"end_at": "latest"` to end at the newest advertised time for the selected model layer or layers, with dataset-wide time metadata as a fallback. Discovery resolves `latest` separately per candidate layer. Omit `start` and `end` for a relative request. A 24-hour window includes both endpoints and may contain 25 hourly samples.

Point-series results include `time_anchor` with the window's UTC end timestamp and its `mode` (`now`, `latest`, or `explicit`). `request_time` records the server's UTC clock at the start of retrieval. `future_timestamps` lists returned model-valid times strictly later than `request_time`, using the original strings from `timestamps`. Use that list to identify the future portion of a mixed window. It is empty when the result contains no future timestamps. Run and publication metadata, when available, provide separate provenance.

The client calls WMS `GetTimeseries` in `EPSG:4326` with a longitude-first bounding box extending 0.001° from the target in each direction. It samples `x=1,y=1` on a `3×3` grid and passes the variable IDs as `query_layers` and the interval as `time=start/end`.

Use a seven-digit string such as `"9447130"` as `location` to resolve a NOAA CO-OPS gauge. An optional `XREDS_MCP_STATION_MAP` environment variable points to a JSON file keyed first by dataset ID, then by station ID. Add mappings only for sampling points vetted for that model and use case. The following demonstration uses the Elliott Bay point verified for SSCOFS.

```json
{
  "sscofs_zarr3": {
    "9447130": {"lat": 47.61, "lon": -122.36}
  }
}
```

The result separates `requested_coordinates` from `wms_query_coordinates` and says whether a configured station mapping was used in `station_mapping_used`. `wms_reported_coordinates` contains the returned CoverageJSON coordinates and is also available under the existing `sampled_coordinates` name. A configured mapping also returns `gauge_distance_m`, the great-circle distance from the gauge to the WMS-reported point. When WMS provides `mesh_node` or `interpolation_method`, the result includes them. Missing values appear as `null`.

Use `"vertical": "surface"` to explicitly select the advertised shallowest model level using its vertical direction. A layer with no vertical axis accepts surface selection and reports a `null` level. For a vertical variable, `depth` sends a single WMS `elevation` in the layer's native vertical units and sign convention. The result includes the actual selected level and its vertical reference when available. SSCOFS `temp` uses negative sigma, a dimensionless vertical coordinate. For example, `"depth": -0.05` selects the closest model level, below the surface. Request layers with different surface levels separately.

### Seattle and Tacoma surface temperature

Call `find_datasets` with the following arguments, then repeat with Tacoma (`9446484`). This fixed window was verified against the live rolling archive. Use a relative window or check the current time range to reproduce it with newer data.

```json
{
  "query": "sea water temperature",
  "dataset_id": "sscofs_zarr3",
  "location": "9447130",
  "start": "2026-12-28T12:00:00Z",
  "end": "2026-12-29T11:00:00Z",
  "vertical": "surface"
}
```

For each station, call `get_point_series` with the same dataset, location, window and vertical selection. Replace `query` with `"variables": ["temp"]`. Both gauges are within the advertised bounding box. At Seattle, retrieval returned zero samples with `reason: "unknown"` because WMS supplied no mesh-domain diagnostic. At Tacoma, retrieval returned 24 hourly samples at approximately −0.01581 sigma. The checks used the gauge coordinates directly and WMS reported no mesh node or interpolation method. Use a vetted station map if a nearby model sampling point is appropriate to your analysis.

In Codex, run [the repository skill](../.agents/skills/xreds-point-series/SKILL.md) with a prompt such as `$xreds-point-series Compare the last 24 hours of SSCOFS surface temperature at Seattle and Tacoma.` The skill uses the configured XREDS MCP connection.

## Verification

Run the mocked tests from the `mcp/` directory.

```sh
.venv/bin/python -m unittest discover -s tests -v
```

Live checks on December 29, 2026 used `sscofs_zarr3`. The time-range endpoint reported `2026-11-29T09:00:00Z` through `2027-01-01T09:00:00Z` before the two-hour example window was selected. A Streamable HTTP client also initialized against the container, listed both tools, found `zeta_mllw`, and retrieved three Elliott Bay timestamps for `zeta` and `zeta_mllw`.

| Live check | Result |
| --- | --- |
| Catalog and dataset discovery | `/datasets` listed 18 datasets. Within SSCOFS, `zeta` and `zeta_mllw` shared the label “Water Surface Elevation” and CF name `sea_surface_height_above_geoid`. The catalog-wide `water level in MLLW` search returned only `sscofs_zarr3/zeta_mllw`, with explicit `datum=mllw`. |
| Elliott Bay at 47.61, −122.36 | One request for `zeta,zeta_mllw` returned three samples per variable in meters. The source reported `12:59:59Z` for the middle sample. |
| Second variable at the same point | `sscofs_zarr3/temp` returned three samples in `degrees_C`. The default selected sigma was about −0.01581. Adding `depth=-0.05` sent `elevation=-0.05`, selected sigma about −0.06053, and returned different values. Live WMS also accepted an out-of-range elevation and silently selected its default surface level. The client rejects that selection using layer metadata. |
| Empty series and station mapping | Seattle CO-OPS gauge `9447130` resolved to 47.60264, −122.3393. At the gauge and in the Elliott Bay window `12:15Z`–`12:20Z`, WMS returned HTTP 200 and zero samples. With the demonstration mapping enabled, the same gauge ID returned three samples from Elliott Bay, 1,754 m from the gauge. |
| Run metadata | The dataset dictionary exposed a model start in `history`. Per-sample run and publication timestamps were absent from the WMS response. |
