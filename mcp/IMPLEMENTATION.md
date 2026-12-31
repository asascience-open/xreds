# XREDS MCP implementation plan

Start with a user who wants to find surface temperature offshore Louisiana, see a map, check the value at a point, and download a small region. Ship discovery and scalar maps first. Enable downloads once the backend reliably applies the requested region. Profiles, currents and comparisons can proceed independently of the download fix.

The [MCP server](server.py) exposes three read-only tools today. Preserve the contracts of `find_variables`, `find_datasets` and `get_point_series`. The other tools below are proposals. Use the [deployed API schema](https://cloud.data.ioos.us/xreds/xreds.json) for route discovery and test each operation against the intended dataset, grid and selectors.

## What we verified on December 31, 2026

The checks used [public XREDS](https://cloud.data.ioos.us/xreds/datasets) and the connected point tools. Direct API results establish backend behavior only. The catalog listed 18 datasets. [Installed plugins](https://cloud.data.ioos.us/xreds/plugins) included WMS `0.13.4.dev54+g24761eae7`, EDR `0.9.1` and OPeNDAP `0.2.0`.

The Gulf case uses `ngofs2_zarr3/temp` at 28.75° N, 90.50° W. The latest advertised time was `2027-01-02T15:00:00Z`. Surface was `-0.012500000186264515` sigma, positive up. Keep these values for fixtures. Resolve the current advertised times for live tests.

| Check | Observed result | Consequence for MCP |
|---|---|---|
| Discovery and point series | The 09:00–21:00 UTC request on January 2 returned 09:00, 12:00 and 15:00, all marked future, with `partial` and `partial_coverage`. | Keep explicit windows and the distinction between advertised and returned coverage. |
| WMS maps | `GetMap` returned nonempty 256 × 146 PNGs for temperature, static bathymetry `h` and currents `u,v`. The temperature legend was 200 × 20. Bounded and unbounded min/max requests returned identical limits. | Support static layers and paired components. Treat min/max as suggested display limits until its spatial scope is confirmed. |
| WMS point and profile | `GetFeatureInfo`, the first of 40 profile levels and the final point-series sample agreed at 18.40595 °C. At Yorktown, `cbofs_zarr3/temp` returned 20 levels at 18:00 UTC with surface last and CF name `sea_water_potential_temperature`. | Reuse the point tool for map inspection. Identify the surface by vertical direction. Preserve each variable's CF name. |
| Subset and export | The size estimate for one model time was 0.3321 MB. The opened NetCDF was 458,752 bytes with 173 nodes, 296 faces and all 40 temperature levels. After converting 0–360 longitudes, 125 nodes were inside the box and 48 outside. | Report the estimate separately from file size. Describe the grid footprint and retain the native coordinates. |
| EDR | The Gulf collection returned HTTP 500. Position, area and cube with the WMS surface sigma returned 404 with a Z-axis selection error. Repeated `bbox` keys returned 422. One comma-separated `bbox` passed parsing. | Test each selector and operation independently. A WMS elevation can fail in EDR. |
| Notebook access | Zarr `.zmetadata` returned 500 for NGOFS2 and CBOFS. Gulf DDS returned 200. A subset DODS request for `temp[0][0][0:1:1]` described 173 sigma entries for a single requested level. | Keep these access methods unverified until clients read the expected values and dimensions. |

## Milestone 1 · Describe, map and download

### Browse the catalog and describe a layer

- Add `list_datasets` for users without a variable, point or time window. Page the IDs from `/datasets` in stable order. Avoid requesting every dictionary or WMS layer just to list IDs. Keep `find_datasets` for point-specific screening.
- Add `describe_dataset(dataset_id, variables?)`. Build the compact inventory from `/dict`, separating data variables from coordinates. Use `/keys` and `/info` for partial metadata when needed. Return names, CF identifiers, units, datum, dimensions, grid location and run metadata where available. Preserve useful fields if a source fails.
- For plotting, use WMS `GetMetadata` with `item=menu` for plottable candidates and `item=layerDetails` for selected layers. Use `GetCapabilities` for advertised operations and CRS. Probe extensions separately. The Gulf capabilities document omitted the working `GetVerticalProfile` operation. Include bounds, styles, vertical levels, positive direction, additional axes and a time summary. Offer bounded UTC date lookup via `item=timesteps&layerName=temp&day=YYYY-MM-DD` for irregular times.
- Reuse [XredsClient](client.py) and [selection helpers](selection.py). Label the source and scope of coverage. `/subset_support/time_range` supplies a dataset interval only. A missing time axis on a confirmed static variable is valid. Missing metadata on a time-dependent layer leaves its coverage unknown.
- Report access by operation with evidence and check time. Distinguish advertised routes, successful reads, explicit selector incompatibilities and unknown availability. Retain the last failure reason. A transient error on one layer must leave other layers usable. Use `/plugins` and `/versions` for diagnostics when behavior changes.

### Render a scalar map and inspect a point

- Add `get_map` with a dataset ID, one native layer, geographic bounds, optional dimensions, colormap and color limits. For time-dependent layers require an exact UTC instant or `latest`. Omit time for confirmed static layers. Resolve surface or native elevation explicitly for vertical layers. Reject ambiguous extra axes and unadvertised instants. Report the resolved time, future flag, native level, units and datum. PNG pixels alone cannot confirm the sampled time.
- Follow the [viewer](../viewer/src/pages/app.tsx) and [metadata requests](../viewer/src/dataset.ts). Transform west, south, east, north to EPSG:3857 for WMS 1.3.0 `GetMap`. Reject invalid Mercator extents and unsupported dateline crossings. Use identical `raster/<colormap>` and `colorscalerange` for map and `GetLegendGraphic`. Query `item=minmax` with the same layer, extent, CRS, time and elevation if limits were omitted. Require explicit limits if a finite increasing pair is unavailable.
- Return bounded MCP image content for both PNGs, reproducible public requests, geographic extent, image CRS, style and limits. Check content type, decoded dimensions and transparent or empty images. Handle XML exceptions and JSON errors even on HTTP 200.
- For a value at a map location, call `get_point_series` with the same start and end at the resolved instant and the same elevation. Verify parity with `GetFeatureInfo` on fixtures. For static values, validate a time-independent feature-info response before offering point inspection.

### Download a spatial and temporal subset

Add `get_data_access` with a dataset ID, exactly one geographic box or closed polygon, an inclusive UTC interval and a format. Start with NetCDF. Return metadata and a public download URL. Keep the transfer out of MCP.

1. Check [export formats](https://cloud.data.ioos.us/xreds/export/formats). Encode one path segment such as `BBOX(-90.6,28.65,-90.4,28.85)&TIME(start,end)` under `/datasets/{id}/subset/{selection}`. Use the identical selection for `dict`, `size/?unit=MB` and `export/{filename}.nc`. Generate a safe filename shorter than 250 characters.
2. Compare the [size estimate](../xreds/plugins/size_plugin.py) against [the current threshold](https://cloud.data.ioos.us/xreds/export/threshold). The [exporter](../xreds/plugins/export.py) uses `dataset.nbytes / 1024**2 < threshold`. Equality fails. The observed threshold was 500 MB. Reject empty selections, unavailable estimates, incompatible units and oversized selections with a reason and narrowing advice. Test HTTP 200 JSON error bodies as well as actual NetCDF files.
3. Report the applied spatial and time selectors and the included variables and levels. This route exports the resulting dataset, including other variables and levels. Never imply variable, surface-only or exact polygon clipping without verifying those semantics. Check coordinates after longitude normalization and account for cells intersecting the boundary.

**Backend release checks** for [SubsetQuery](../xreds/plugins/subset_plugin.py)

- A local dataset with no recognized grid survived all spatial retries unchanged. Make exhaustion return an explicit error on both sizing and export. Test native topology, successful `nv` and `element` retries, total failure and a valid time-only selection. Withhold spatial download links until deployed behavior passes.
- Two different boxes with the same time produced the same string identifier because `SubsetQuery.__str__` omits `bbox`. The subset dataset ID uses that string. Include all selectors in a stable identifier, including full polygon coordinates. Before enabling cached subset reads, alternate two disjoint regions at one time and verify distinct metadata and chunks on repeat reads.

## Milestone 2 · Profiles, currents and comparisons

| Workflow | Implementation and acceptance criteria |
|---|---|
| `get_vertical_profile` | Reuse station mapping or explicit coordinates, one variable and one exact UTC instant. Request WMS `GetVerticalProfile` with `elevation=all`. Validate the returned time, axis names, shape and value count. Keep nulls aligned with native levels. Preserve requested, query and reported coordinates, units and positive direction. Test both orders of dimensionless sigma levels against the surface point series. Reject a layer without a vertical axis. |
| Current and wind maps | Extend `get_map` with an ordered eastward/northward pair. Check grid location, component orientation, compatible units, time, level and combined styles via `layerName=u,v`. Start with `vector-arrow`. Reject incompatible or staggered pairs unless a verified backend operation aligns them. Verify arrows and magnitude legend separately. |
| Compare locations or models | Orchestrate bounded calls to `get_point_series` in the skill. Resolve one explicit UTC window for all calls. Keep successful results, individual failures, sample coordinates, coverage and future flags. Align by actual timestamps. Check CF meaning, units, datum and vertical reference before computing differences. Add batching only if needed. |
| Datum-specific water levels | Discover variables produced by the configured [VDatum extension](../xreds/extensions/vdatum.py). Verify an explicit MLLW match across inventory, series and maps. Reject missing or conflicting datum evidence. Do not infer a conversion from a station ID or a variable name. |

## Milestone 3 · Regional data and notebook access

- Add `get_subset` for bounded numeric results. Read `/datasets/{id}/edr/` and each global `/edr/{operation}/formats` registry. Test position and area with WKT `POINT` and `POLYGON` in `coords`, and cube with one `bbox=west,south,east,north`. Verify the schema's `parameters` and `format` against the EDR plugin aliases `parameter-name` and `f` by checking which variables and encoding arrive. Test `datetime`, `z`, CRS and sampling method independently. Never retry a failed selection by silently dropping it.
- Start with CoverageJSON. Verify returned variables, coordinates, time, vertical axis, shape and null values. Guard against nearest-time substitutions for single instants. Test small requests on each supported grid type. Offer EDR position as a profile alternative only after parity tests. For larger results offer a verified link with equivalent selectors or ask for a smaller region.
- Extend `get_data_access` by operation. The EDR registries advertise CSV, GeoJSON, Parquet and NetCDF alongside CoverageJSON, with GeoTIFF for cube. Decode a small response and check data and georeferencing before enabling each format. Keep EDR limits separate from the NetCDF export threshold.
- For Zarr, open the `zarr/` store and read metadata and a bounded chunk. For OPeNDAP, inspect `opendap.dds` and `opendap.das`, then decode a constrained `opendap.dods` read. Compare dimensions, times and values with a known small subset. Verify full and subset paths separately. Distinguish client-side slicing from server-applied selectors.

## Integration and release

- Keep typed inputs and tool registration in [server.py](server.py), upstream parsing in [client.py](client.py) and shared selection logic in [selection.py](selection.py). Configure a public HTTPS XREDS root for returned URLs, preserving ingress prefixes. The [Kubernetes backend](k8s/deployment.yaml) uses internal DNS. Never publish internal URLs or accept caller-supplied upstream hosts. Test deployments with and without a public root.
- Bound metadata fan-out, image pixels and bytes, polygon vertices, inline values, total response bytes and batch concurrency. Exercise each limit and malformed responses. Keep exact-time behavior. Any future nearest-time choice requires explicit opt-in and the actual offset.
- Add `xreds-map` and `xreds-subset-export` as their tools ship. Extend [xreds-point-series](../.agents/skills/xreds-point-series/SKILL.md) for profiles and comparisons. Update the [single-skill packager](package_plugin.py), tool descriptions, [HTTP tool inventory tests](tests/test_http.py), [container contents](Dockerfile) and [deployment instructions](README.md) together.
- Run `python -m unittest discover -s tests -v` from `mcp/` with its dependencies. All 20 existing tests passed on the reviewed working tree. Add offline fixtures for each new operation and failure. Exercise stdio and Streamable HTTP, inspect the ZIP and verify tool discovery, both images and downloadable files from the installed plugin before release.

## Repeatable acceptance checks

1. **Gulf map and point.** Use the latest advertised `temp` time and surface level. Render bounds `[-91, 28.5, -90, 29]` with Viridis and 10–30 °C limits. Verify the legend, query the center and compare with the profile surface. Also render `h` without time and `u,v` at a shared level and time.
2. **Gulf download.** Use the smaller box above with start equal to end at that instant. Inspect the opened NetCDF, compare its time and grid dimensions to the subset dictionary and check spatial overlap. Repeat with a polygon. Test equality, oversize, failed spatial selection and cache separation with local fixtures.
3. **Partial coverage.** Freeze the request clock at December 31, 2026 and use the January 2 case above for regression tests. For a live check extend the request past the latest advertised time. Derive the future flags from the actual request clock.
4. **Point regressions.** Keep Yorktown potential-temperature discovery, Tacoma's `00:59:59Z` exact-time mismatch and Seattle's empty result with unknown cause. Use wet/dry or mesh diagnostics only when supplied. Investigate the Gulf-excluding `gomofs_zarr3` bounds against source coordinates before relying on that footprint. See the [accuracy backlog](TODO.md).
