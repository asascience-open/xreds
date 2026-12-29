# XREDS MCP server

The standalone server exposes two read-only MCP tools over stdio and Streamable HTTP. It uses the deployed XREDS API and the IOOS Standard Knowledge Python library. To try another Xpublish deployment, set `XREDS_BASE_URL` to its API root. The deployment must expose the dataset listing, Xarray dictionary metadata, and WMS point-series routes. [Live API docs](https://cloud.data.ioos.us/xreds/docs) · [OpenAPI schema](https://cloud.data.ioos.us/xreds/xreds.json) · [IOOS Standard Knowledge](https://github.com/ioos/standard_knowledge/)

## Launch over stdio

From the `mcp/` directory, use Python 3.12 or newer and a separate virtual environment.

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python server.py
```

Most stdio clients launch the process themselves. Replace both paths with the absolute path to this checkout.

```json
{
  "mcpServers": {
    "xreds": {
      "command": "/absolute/path/to/xreds/mcp/.venv/bin/python",
      "args": ["/absolute/path/to/xreds/mcp/server.py"],
      "env": {
        "XREDS_BASE_URL": "https://cloud.data.ioos.us/xreds"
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

### Kubernetes

The manifests in [`k8s/`](k8s/) create the `xreds-mcp` Deployment and `xreds-mcp-service` ClusterIP Service. From the repository root, replace the image, namespace, and host below. Authenticate to your registry and select the desired Kubernetes context before running these commands. Use a unique tag or digest for each release.

```sh
mcp_image=registry.example.org/xreds-mcp:release-tag
mcp_namespace=default
mcp_host=mcp.example.org
docker tag xreds-mcp:local "$mcp_image"
docker push "$mcp_image"

kubectl -n "$mcp_namespace" create configmap xreds-mcp-config \
  --from-literal=XREDS_MCP_ALLOWED_HOSTS="$mcp_host" \
  --dry-run=client -o yaml | kubectl -n "$mcp_namespace" apply -f -
kubectl -n "$mcp_namespace" apply -f mcp/k8s/service.yaml
kubectl set image --local -f mcp/k8s/deployment.yaml xreds-mcp="$mcp_image" -o yaml \
  | kubectl -n "$mcp_namespace" apply -f -
kubectl -n "$mcp_namespace" rollout status deployment/xreds-mcp
```

The ConfigMap also accepts `XREDS_BASE_URL` and `XREDS_MCP_DATUM_FIELD`. For a station map, mount the JSON file and set `XREDS_MCP_STATION_MAP` to its mounted path. Restart the Deployment after changing its environment ConfigMap. If you deploy with Kustomize, use `mcp/k8s` as a base and set the `xreds-mcp` image in your overlay.

Test the service before wiring up ingress. Connect an MCP client to `http://127.0.0.1:8091/mcp` through this port forward.

```sh
kubectl -n "$mcp_namespace" port-forward service/xreds-mcp-service 8091:8091
```

In your ingress repository, route your public MCP URL to `xreds-mcp-service:8091` in the Deployment's namespace. Forward the request to `/mcp` on the backend and preserve its headers. Terminate TLS and enforce your client authentication at ingress. Keep `/healthz` available to Kubernetes probes inside the cluster.

The MCP transport validates the `Host` and, when present, `Origin` headers. Set `XREDS_MCP_ALLOWED_HOSTS` to the comma-separated Host values the application will receive. Loopback hosts are already allowed for local clients and port forwards. If a client sends an `Origin` header, add the exact trusted origin, including scheme, to `XREDS_MCP_ALLOWED_ORIGINS`. These allowlists validate request headers. Client authentication is handled by ingress.

## Discover variables

Call `find_variables` with these arguments. Omit `dataset_id` to search the catalog. A catalog search lists datasets whose metadata could not be read in `unavailable_datasets`.

```json
{
  "query": "water level in MLLW",
  "dataset_id": "sscofs_zarr3"
}
```

Results include dataset and native variable IDs, CF standard name, long name, units, dimensions, datum, and a ranking score. Use the native `variable_id` in retrieval calls. Standard Knowledge expands human terms, while exact native IDs and local long names can rank independently of the vocabulary. Free-text vocabulary matches are used when stronger matches are absent. Datum qualifiers are matched against explicit variable metadata. The server checks `vertical_datum` then falls back to the current `datum` attribute. Set `XREDS_MCP_DATUM_FIELD` to choose a different preferred field name.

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

Use ISO 8601 timestamps with a UTC offset. Each variable's `values` array aligns with the shared `timestamps` array. Source timestamps and null values are preserved. HTTP 200 with zero timestamps returns `status: "empty"` and empty arrays. Unsupported selections, malformed CoverageJSON, and HTTP failures produce MCP tool errors. XREDS can return an empty series for either a point outside the mesh or a window with no samples. Run or publication metadata is included when exposed. Dataset-wide metadata applies to the dataset snapshot as a whole.

The client calls WMS `GetTimeseries` in `EPSG:4326` with a longitude-first bounding box extending 0.001° from the target in each direction. It samples `x=1,y=1` on a `3×3` grid and passes the variable IDs as `query_layers` and the interval as `time=start/end`.

Use a seven-digit string such as `"9447130"` as `location` to resolve a NOAA CO-OPS gauge. An optional `XREDS_MCP_STATION_MAP` environment variable points to a JSON file keyed first by dataset ID, then by station ID. Add mappings only for sampling points vetted for that model and use case. The following demonstration uses the Elliott Bay point verified for SSCOFS.

```json
{
  "sscofs_zarr3": {
    "9447130": {"lat": 47.61, "lon": -122.36}
  }
}
```

The result gives the gauge's `requested_coordinates` and WMS `sampled_coordinates`. The CoverageJSON axes report the WMS query point. A configured mapping also returns `gauge_distance_m`, the great-circle distance from the gauge to the reported sampling point.

For a vertical variable, `depth` sends a single WMS `elevation` in the layer's native vertical units, with the layer's sign convention. The client checks available levels using WMS `GetMetadata` and returns the selected vertical coordinate and its reference when WMS includes them. SSCOFS `temp` uses negative sigma, a dimensionless vertical coordinate. Use `"variables": ["temp"]` and `"depth": -0.05` in the example to sample below the default surface layer. WMS selected the nearest model level in the live check.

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
