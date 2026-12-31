# XREDS MCP handoff

## Branch state

- `feature/xreds-mcp` tracks `origin/feature/xreds-mcp`. Local commit `c72b20f` adds forecast labeling to `get_point_series`. Responses report `request_time`, the resolved `time_anchor`, and the original timestamps of any model values later than the request time in `future_timestamps`.
- `find_datasets` checks advertised geographic bounds before pruning weak vocabulary matches. Generic water-temperature queries recognize potential temperature as a related match and preserve the source CF standard name. The [backlog](TODO.md) also tracks the Tacoma timestamp offset as an upstream data issue.
- Rebuild `xreds-mcp:local` from the current checkout before container testing. The prior local image predates the forecast and discovery changes. See the [local run instructions](README.md#container).

## Verification

- All 20 MCP tests passed, including the Yorktown regression and the forecast window that spans past and future samples. From `mcp/`, run `python -m unittest discover -s tests -v` with the dependencies from `requirements.txt`. The restricted coding sandbox blocked the socket operation asyncio uses to wake its event loop from a worker thread. The full suite passed outside that sandbox.
- A live, dataset-scoped `sea water temperature` query at `37.23, -76.48` with a 24-hour `latest` window returned `cbofs_zarr3` variable `temp`. It reported `standard_name: sea_water_potential_temperature`, `match_type: related_standard_name`, and `spatial_status: within_bounds`. The same check against the legacy `cbofs` entry got HTTP 500 from `/datasets/cbofs/dict`.
- The earlier SSCOFS comparison returned 24 surface-temperature samples at Tacoma (`9446484`) and zero at Seattle (`9447130`). Seattle reported `reason: unknown`. The [Gulf check](IMPLEMENTATION.md#what-we-verified-on-december-31-2026) verified live future flags and partial coverage. See the [Seattle and Tacoma example](README.md#seattle-and-tacoma-surface-temperature).

## Open work

1. **Seattle WMS diagnostics.** Have WMS report wet/dry or mesh membership and sampling details when the grid can establish them. Keep `unknown` when the evidence is missing.
2. **Tacoma SSCOFS time axis.** Compare the authoritative model-valid time, the decoded Zarr time coordinate, and the WMS output for the `00:59:59Z` sample. If the intended time is `01:00:00Z`, correct the stage that introduces the offset and verify an exact request. Preserve exact matching in MCP.
3. **Production rollout.** Build and publish the current MCP image, route and verify the HTTPS `/mcp` endpoint, then generate and upload the connection and skill ZIP against that URL. ZIP generation was checked locally with a sample URL. Follow the [deployment and upload steps](README.md#distribute-the-mcp-connection-and-skill).
