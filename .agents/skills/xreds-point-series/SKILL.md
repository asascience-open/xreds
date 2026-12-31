---
name: xreds-point-series
description: Use the XREDS MCP tools for model point time series, including NOAA CO-OPS stations, surface or depth selection, and comparisons across locations or models.
---

# XREDS point series

- When the dataset or native variable ID is unclear, call `find_datasets` with the variable query, location, time window, and any requested datum or vertical selection. Use `find_variables` for variable lookup alone.
- Treat `uncovered` as a metadata exclusion and read the reason. Among the remaining layers, prefer a good variable match and advertised time, vertical, and spatial metadata that fits the request. `unknown` can still yield data. Use `get_point_series` to verify the best candidates. If one is empty and the user left the dataset choice open, try the next suitable candidate.
- Pass a named NOAA CO-OPS gauge as its seven-digit station ID when known. For SSCOFS comparisons, Seattle is `9447130` and Tacoma is `9446484`. Surface temperature uses the native ID `temp` in `sscofs_zarr3`. Pass `vertical: "surface"` for explicit surface requests. Use numeric `depth` only in the layer's native units. A sigma level is dimensionless.
- For “last 24 hours,” use `relative_window: {"hours": 24, "end_at": "now"}`. Use `end_at: "latest"` when the user asks for the most recent available model window. For comparisons, anchor all calls to the same resolved UTC window by reusing its explicit start and end. Check units, datum, and vertical reference before comparing values.
- Use `time_anchor` to report how the window ended. Identify any timestamps listed in `future_timestamps` as future model values relative to `request_time`, including when a series spans both recent history and future times.
- Report the actual returned range and sample count for each point. Explain an `empty` or `partial` result using the reported reason. If the reason is `unknown`, say the backend could not determine the cause. When a station map was applied, identify the WMS query point separately from the gauge and use the mesh node or interpolation method only if reported.
