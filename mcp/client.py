import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from urllib.parse import quote

import httpx
from discovery import (
    FREE_TEXT_SCORE, RELATED_STANDARD_SCORE, candidate_standards, canonical_datum,
    datum_matches, match_score, normalize, split_query,
)
from selection import (
    Coordinates, RelativeWindow, SelectionError, TimeRange, Vertical, instant, outside_bounds,
    relative_bounds, resolve_window, supports_depth, time_range_json, utc_string, vertical_options,
)


DEFAULT_BASE_URL = "https://cloud.data.ioos.us/xreds"
COOPS_STATIONS = "https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi/stations"


def dataset_path(dataset_id: str) -> str:
    if not dataset_id.strip() or dataset_id in (".", "..") or "/" in dataset_id or "\\" in dataset_id:
        raise SelectionError("Use an exact dataset ID from GET /datasets.")
    return f"datasets/{quote(dataset_id, safe='')}"


def distance_m(start: Coordinates, end: Coordinates) -> float:
    lat1, lat2 = math.radians(start.lat), math.radians(end.lat)
    dlon = math.radians(end.lon - start.lon)
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * 6_371_008.8 * math.asin(min(1, math.sqrt(a)))


def run_metadata(data: dict) -> dict:
    """Keep original keys and values without assigning a run to individual timestamps."""
    metadata = {}
    for source in (data, data.get("attrs", {}), data.get("metadata", {})):
        if not isinstance(source, dict):
            continue
        for key, value in source.items():
            name = normalize(key).replace(" ", "_")
            if (
                name in {"history", "date_created", "date_modified", "date_issued", "issued",
                         "forecast_reference_time", "forecast_issue_time", "analysis_time",
                         "initialization_time", "reference_time", "creation_time"}
                or any(word in name.split("_") for word in ("run", "publication", "published"))
            ):
                metadata[key] = value
    return metadata


def validate_vertical(depth: float | None, vertical: Vertical | None) -> None:
    if depth is not None and vertical is not None:
        raise SelectionError("Supply either depth or vertical.")
    if depth is not None and not math.isfinite(depth):
        raise SelectionError("Use a finite numeric elevation in the dataset's native vertical units.")


def advertised_range(times: list[datetime] | None, fallback: TimeRange | None) -> TimeRange | None:
    if times is None:
        return fallback
    return (times[0], times[-1]) if times else None


def no_samples(window: TimeRange, times: list[datetime] | None, bounds: TimeRange | None) -> bool:
    start, end = window
    if times is not None:
        return not any(start <= sample <= end for sample in times)
    return bounds is not None and (end < bounds[0] or start > bounds[1])


def series_status(response: dict, actual: list[datetime], window: TimeRange, layers: dict,
                  available: dict, target: Coordinates) -> tuple[str, str | None]:
    backend_reason = response["backend_reason"]
    if not actual:
        if all(outside_bounds(layer["details"], target) is True for layer in layers.values()):
            return "empty", "out_of_domain"
        if backend_reason in ("out_of_domain", "no_samples_in_window"):
            return "empty", backend_reason
        if all(no_samples(window, layer["times"], available[name]) for name, layer in layers.items()):
            return "empty", "no_samples_in_window"
        return "empty", "unknown"

    start, end = window
    for name, layer in layers.items():
        values = response["series"][name]["values"]
        bounds = available[name]
        if (bounds is not None and (start < bounds[0] or end > bounds[1])) or None in values:
            return "partial", "partial_coverage"
        times = layer["times"]
        if times is not None and {time for time in times if start <= time <= end}.difference(actual):
            return "partial", "partial_coverage"
    if backend_reason == "partial_coverage":
        return "partial", backend_reason
    return "ok", None


def coverage_field(coverage: dict, name: str):
    for source in (coverage.get("metadata"), coverage.get("domain"), coverage):
        if isinstance(source, dict) and source.get(name) is not None:
            return source[name]
    return None


class XredsClient:
    def __init__(
        self,
        http: httpx.Client,
        base_url: str = DEFAULT_BASE_URL,
        datum_field: str = "vertical_datum",
        station_points: dict[str, dict[str, Coordinates]] | None = None,
    ):
        self.http = http
        self.base_url = base_url.rstrip("/")
        self.datum_field = datum_field
        self.station_points = station_points or {}

    def _get_json(self, url: str, service: str, operation: str, params: dict | None = None):
        try:
            response = self.http.get(url, params=params)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            detail = ""
            try:
                body = exc.response.json()
                if isinstance(body, dict):
                    detail = body.get("detail") or body.get("message") or body.get("error") or ""
            except ValueError:
                pass
            status = f"{service} could not serve {operation} (HTTP {exc.response.status_code})"
            raise SelectionError(f"{status}. {str(detail)[:400]}".rstrip()) from exc
        except httpx.RequestError as exc:
            raise SelectionError(f"{service} request failed for {operation} ({type(exc).__name__}).") from exc

        try:
            return response.json()
        except ValueError as exc:
            raise SelectionError(f"{service} returned an unreadable JSON response for {operation}.") from exc

    def _get(self, path: str, params: dict | None = None):
        operation = f"{params['request']} at {path}" if params else path
        return self._get_json(f"{self.base_url}/{path}", "XREDS", operation, params)

    def _dataset_dict(self, dataset_id: str) -> dict:
        raw = self._get(f"{dataset_path(dataset_id)}/dict")
        if not isinstance(raw, dict) or not isinstance(raw.get("data_vars"), dict):
            raise SelectionError(f"XREDS returned invalid variable metadata for {dataset_id}.")
        return raw

    def _variable(self, dataset_id: str, variable_id: str, raw: dict) -> dict:
        attrs = raw.get("attrs", {})
        return {
            "dataset_id": dataset_id,
            "variable_id": variable_id,
            "long_name": attrs.get("long_name"),
            "standard_name": attrs.get("standard_name"),
            "units": attrs.get("units"),
            "dimensions": raw.get("dims", []),
            "datum": attrs.get(self.datum_field) or attrs.get("datum"),
        }

    def find_variables(self, query: str, dataset_id: str | None = None) -> dict:
        return self._find_variables(query, dataset_id)

    def _find_variables(
        self, query: str, dataset_id: str | None, datum: str | None = None, *, report_unavailable: bool = False,
        include_free_text_matches: bool = False,
    ) -> dict:
        term, query_datum = split_query(query)
        if datum is not None:
            datum = canonical_datum(datum)
            if not datum or (query_datum and datum != query_datum):
                raise SelectionError("Supply one valid datum qualifier.")
        datum = datum or query_datum
        term = normalize(term)
        if not term:
            raise SelectionError("Enter a native variable ID, a CF standard name, or a description.")

        datasets = [dataset_id] if dataset_id is not None else self._get("datasets")
        if not isinstance(datasets, list) or not all(isinstance(item, str) for item in datasets):
            raise SelectionError("XREDS returned an invalid dataset list.")

        candidates = candidate_standards(term)
        matches = []
        unavailable = {}

        def discover(identifier: str) -> list[dict]:
            metadata = self._dataset_dict(identifier)
            result = []
            for native_id, raw in metadata["data_vars"].items():
                variable = self._variable(identifier, native_id, raw)
                if datum and not datum_matches(variable["datum"], datum):
                    continue
                score = match_score(term, variable, candidates)
                if score:
                    variable["score"] = score
                    if score == RELATED_STANDARD_SCORE:
                        variable["match_type"] = "related_standard_name"
                    result.append(variable)
            return result

        if dataset_id is not None and not report_unavailable:
            matches = discover(dataset_id)
        else:
            with ThreadPoolExecutor(max_workers=4) as pool:
                jobs = {identifier: pool.submit(discover, identifier) for identifier in datasets}
                for identifier, job in jobs.items():
                    try:
                        matches.extend(job.result())
                    except SelectionError as exc:
                        unavailable[identifier] = str(exc)
            if not report_unavailable and unavailable and len(unavailable) == len(jobs):
                first = next(iter(unavailable.values()))
                raise SelectionError(f"XREDS variable metadata was unavailable for every dataset. {first}")

        matches.sort(key=lambda item: (-item["score"], item["dataset_id"], item["variable_id"]))
        # Vocabulary descriptions can mention related phenomena incidentally.
        if not include_free_text_matches and matches and matches[0]["score"] > FREE_TEXT_SCORE:
            matches = [match for match in matches if match["score"] > FREE_TEXT_SCORE]
        return {"matches": matches, "datum_qualifier": datum, "unavailable_datasets": unavailable}

    def _station_location(self, station_id: str) -> Coordinates:
        if not re.fullmatch(r"[0-9]{7}", station_id):
            raise SelectionError("Enter a seven-digit NOAA CO-OPS station ID or provide lat/lon.")
        raw = self._get_json(f"{COOPS_STATIONS}/{station_id}.json", "NOAA CO-OPS", f"station {station_id}")
        try:
            station = next(item for item in raw["stations"] if str(item["id"]) == station_id)
            return Coordinates(lat=station["lat"], lon=station["lng"])
        except (KeyError, TypeError, ValueError, StopIteration) as exc:
            raise SelectionError(f"NOAA CO-OPS did not provide coordinates for station {station_id}.") from exc

    def _query_point(self, dataset_id: str, requested: Coordinates, station_id: str | None) -> tuple[Coordinates, bool]:
        mapped = self.station_points.get(dataset_id, {}).get(station_id)
        return (mapped, True) if mapped is not None else (requested, False)

    def _layer_info(self, wms: str, variable: str) -> dict:
        try:
            details = self._get(wms, {
                "service": "WMS", "version": "1.3.0", "request": "GetMetadata",
                "item": "layerDetails", "layerName": variable,
            })
            if not isinstance(details, dict) or details.get("layerName") != variable:
                raise SelectionError(f"XREDS did not provide layer details for {variable}.")
        except SelectionError as exc:
            return {"details": {}, "times": None, "vertical": None, "error": str(exc)}

        advertised_times = details.get("timesteps")
        try:
            times = sorted({instant(value) for value in advertised_times}) if isinstance(advertised_times, list) else None
        except (TypeError, ValueError, OverflowError):
            times = None
        return {"details": details, "times": times, "vertical": vertical_options(details), "error": None}

    def _dataset_time_range(self, path: str) -> TimeRange | None:
        try:
            payload = self._get(f"{path}/subset_support/time_range")
            first, last = instant(payload["min_time"]), instant(payload["max_time"])
            return (first, last) if first <= last else None
        except (SelectionError, KeyError, TypeError, ValueError, OverflowError):
            return None

    def _selected_elevation(self, layers: dict, depth: float | None, vertical: Vertical | None) -> float | None:
        if depth is None and vertical is None:
            return None

        elevations = set()
        for variable, layer in layers.items():
            options = layer["vertical"]
            if options is None:
                raise SelectionError(f"Vertical metadata is unavailable for {variable}. {layer['error'] or ''}".strip())
            if not options["levels"]:
                continue
            if vertical == "surface":
                if options["surface"] is None:
                    raise SelectionError(f"The vertical direction for {variable} is unavailable.")
                elevations.add(options["surface"])
            elif not supports_depth(options, depth):
                raise SelectionError(f"Elevation {depth} is outside the supported range for {variable}.")
            else:
                elevations.add(depth)
        if not elevations and depth is not None:
            raise SelectionError("XREDS does not advertise an elevation axis for the selected variables.")
        if len(elevations) > 1:
            raise SelectionError("The variables have different surface levels. Request them separately.")
        return next(iter(elevations), None)

    def find_datasets(
        self,
        query: str,
        location: str | Coordinates,
        start: str | None = None,
        end: str | None = None,
        depth: float | None = None,
        *,
        vertical: Vertical | None = None,
        datum: str | None = None,
        relative_window: RelativeWindow | None = None,
        dataset_id: str | None = None,
    ) -> dict:
        window = resolve_window(start, end, relative_window, datetime.now(UTC))
        validate_vertical(depth, vertical)
        station_id = location if isinstance(location, str) else None
        requested = self._station_location(station_id) if station_id is not None else location
        discovery = self._find_variables(
            query, dataset_id, datum, report_unavailable=True, include_free_text_matches=True,
        )
        grouped = {}
        for match in discovery["matches"]:
            grouped.setdefault(match["dataset_id"], []).append(match)

        def candidate(item):
            identifier, matches = item
            target, mapped = self._query_point(identifier, requested, station_id)
            path = dataset_path(identifier)
            wms = f"{path}/wms/"
            layers = {match["variable_id"]: self._layer_info(wms, match["variable_id"]) for match in matches}
            fallback = self._dataset_time_range(path) if any(layer["times"] is None for layer in layers.values()) else None
            variables = [
                self._dataset_variable(match, layers[match["variable_id"]], target, window,
                                       relative_window, fallback, depth)
                for match in matches
            ]
            return {
                "dataset_id": identifier,
                "wms_query_coordinates": target.model_dump(),
                "station_mapping_used": mapped,
                "variables": variables,
            }

        with ThreadPoolExecutor(max_workers=4) as pool:
            screened = list(pool.map(candidate, grouped.items()))

        # An out-of-bounds match must not suppress weaker matches near the request point.
        spatial_groups_with_strong_matches = {
            variable["spatial_status"]
            for dataset in screened for variable in dataset["variables"]
            if variable["score"] > FREE_TEXT_SCORE
        }
        datasets = []
        for dataset in screened:
            variables = [
                variable for variable in dataset["variables"]
                if variable["score"] > FREE_TEXT_SCORE
                or variable["spatial_status"] not in spatial_groups_with_strong_matches
            ]
            if variables:
                uncovered = all(variable["coverage_status"] == "uncovered" for variable in variables)
                datasets.append({
                    **dataset,
                    "variables": variables,
                    "variable_ids": [variable["variable_id"] for variable in variables],
                    "coverage_status": "uncovered" if uncovered else "unknown",
                })
        datasets.sort(key=lambda item: item["coverage_status"] == "uncovered")
        return {
            "station_id": station_id,
            "requested_coordinates": requested.model_dump(),
            "datum_qualifier": discovery["datum_qualifier"],
            "requested_time_range": time_range_json(window),
            "candidates": datasets,
            "unavailable_datasets": discovery["unavailable_datasets"],
        }

    def _dataset_variable(
        self, match: dict, layer: dict, target: Coordinates, window: TimeRange | None,
        relative_window: RelativeWindow | None, fallback: TimeRange | None, depth: float | None,
    ) -> dict:
        times = layer["times"]
        available = advertised_range(times, fallback)
        if window is None and available is not None:
            window = relative_bounds(relative_window, available[1])
        outside = outside_bounds(layer["details"], target)
        options = layer["vertical"]
        reason = "unknown"
        if outside:
            reason = "out_of_domain"
        elif window is not None and no_samples(window, times, available):
            reason = "no_samples_in_window"
        elif depth is not None and options is not None and (not options["levels"] or not supports_depth(options, depth)):
            reason = "unsupported_vertical"

        unavailable = [
            field for field, missing in (
                ("spatial_bounds", outside is None), ("wms_timesteps", times is None),
                ("available_time_range", available is None and times != []), ("vertical_selections", options is None),
                ("surface_level", options is not None and bool(options["levels"]) and options["surface"] is None),
            ) if missing
        ]
        result = {
            **match,
            "available_time_range": time_range_json(available),
            "time_range_source": "wms_layer" if times is not None else "dataset" if fallback else None,
            "requested_time_range": time_range_json(window),
            "vertical_selections": options,
            "spatial_bounds": layer["details"].get("bbox") if outside is not None else None,
            "spatial_status": "unknown" if outside is None else "outside_bounds" if outside else "within_bounds",
            "coverage_status": "unknown" if reason == "unknown" else "uncovered",
            "reason": reason,
            "unavailable_metadata": unavailable,
        }
        if layer["error"]:
            result["metadata_error"] = layer["error"]
        return result

    def get_point_series(
        self,
        dataset_id: str,
        variables: list[str],
        location: str | Coordinates,
        start: str | None = None,
        end: str | None = None,
        depth: float | None = None,
        *,
        vertical: Vertical | None = None,
        relative_window: RelativeWindow | None = None,
    ) -> dict:
        request_time = datetime.now(UTC)
        window = resolve_window(start, end, relative_window, request_time)
        validate_vertical(depth, vertical)
        if not variables or len(variables) != len(set(variables)) or any("," in item for item in variables):
            raise SelectionError("Supply a nonempty list of distinct native variable IDs.")

        raw = self._dataset_dict(dataset_id)
        missing = [name for name in variables if name not in raw["data_vars"]]
        if missing:
            raise SelectionError(f"Unknown variable IDs for {dataset_id}: {', '.join(missing)}. Use find_variables.")

        station_id = location if isinstance(location, str) else None
        requested = self._station_location(station_id) if station_id is not None else location
        target, mapped = self._query_point(dataset_id, requested, station_id)
        path = dataset_path(dataset_id)
        wms = f"{path}/wms/"
        layers = {name: self._layer_info(wms, name) for name in variables}
        fallback = self._dataset_time_range(path) if any(layer["times"] is None for layer in layers.values()) else None
        available = {name: advertised_range(layer["times"], fallback) for name, layer in layers.items()}
        if window is None:
            endpoints = [bounds[1] for bounds in available.values() if bounds is not None]
            if not endpoints:
                raise SelectionError(f"The latest model time is unavailable for {dataset_id}. Supply an explicit window.")
            window = relative_bounds(relative_window, max(endpoints))

        elevation = self._selected_elevation(layers, depth, vertical)
        variable_metadata = {name: self._variable(dataset_id, name, raw["data_vars"][name]) for name in variables}
        response = self._point_series(wms, dataset_id, variable_metadata, target, window, elevation)
        timestamps = response["timestamps"]
        actual = [instant(value) for value in timestamps]
        status, reason = series_status(
            response, actual, window, layers, available, target,
        )
        result = {
            "status": status,
            "reason": reason,
            "dataset_id": dataset_id,
            "variable_ids": variables,
            "station_id": station_id,
            "requested_coordinates": requested.model_dump(),
            "wms_query_coordinates": target.model_dump(),
            "station_mapping_used": mapped,
            "sampled_coordinates": response["reported_coordinates"].model_dump(),
            "wms_reported_coordinates": response["reported_coordinates"].model_dump(),
            "mesh_node": response["mesh_node"],
            "interpolation_method": response["interpolation_method"],
            "request_time": utc_string(request_time),
            "time_anchor": {
                "mode": relative_window.end_at if relative_window is not None else "explicit",
                "timestamp": utc_string(window[1]),
            },
            "requested_time_range": time_range_json(window),
            "returned_time_range": time_range_json((min(actual), max(actual))) if actual else None,
            "timestamps": timestamps,
            "future_timestamps": [source for source, time in zip(timestamps, actual) if time > request_time],
            "series": response["series"],
        }
        if mapped:
            result["gauge_distance_m"] = distance_m(requested, response["reported_coordinates"])
        if response["level"] is not None or depth is not None or vertical is not None:
            reference = response["vertical_reference"]
            if reference is None and elevation is not None:
                options = [layer["vertical"] for layer in layers.values() if layer["vertical"] and layer["vertical"]["levels"]]
                axes = {(option["units"], option["positive"]) for option in options}
                if len(axes) == 1:
                    units, direction = axes.pop()
                    reference = {"units": units, "positive": direction} if units or direction else None
            result["elevation"] = {
                "requested": vertical or depth,
                "sampled": response["level"],
                "reference": reference,
            }
            if vertical is not None:
                result["elevation"]["requested_model_level"] = elevation
        metadata = {source: fields for source, fields in (
            ("dataset", run_metadata(raw)), ("coverage", response["run_metadata"]),
        ) if fields}
        if metadata:
            result["metadata"] = metadata
        return result

    def _point_series(
        self, wms: str, dataset_id: str, variables: dict, target: Coordinates,
        window: TimeRange, elevation: float | None,
    ) -> dict:
        start, end = map(utc_string, window)
        params = {
            "service": "WMS", "version": "1.3.0", "request": "GetTimeseries",
            "crs": "EPSG:4326",
            # XREDS expects longitude first for this WMS operation.
            "bbox": f"{target.lon - .001:.12g},{target.lat - .001:.12g},"
                    f"{target.lon + .001:.12g},{target.lat + .001:.12g}",
            "width": 3, "height": 3, "x": 1, "y": 1,
            "query_layers": ",".join(variables), "time": f"{start}/{end}",
        }
        if elevation is not None:
            params["elevation"] = elevation

        coverage = self._get(wms, params)
        try:
            if coverage["type"] != "Coverage":
                raise ValueError("Expected a single Coverage")
            domain = coverage["domain"]
            axes = domain["axes"]
            timestamps = axes["t"]["values"]
            if not isinstance(timestamps, list):
                raise ValueError("Invalid time axis")
            # A single WMS instant can return the nearest sample outside the request.
            included = [index for index, timestamp in enumerate(map(instant, timestamps))
                        if window[0] <= timestamp <= window[1]]
            [lon], [lat] = axes["x"]["values"], axes["y"]["values"]
            sampled = Coordinates(lat=lat, lon=lon)
            vertical = axes.get("z", {}).get("values", [])
            if (not isinstance(vertical, list) or len(vertical) > 1
                    or (elevation is not None and included and not vertical)
                    or any(not isinstance(level, (int, float)) or not math.isfinite(level) for level in vertical)):
                raise ValueError("Expected a single elevation")
            series = {}
            for name, variable in variables.items():
                series_range = coverage["ranges"][name]
                values = series_range["values"]
                shape = series_range["shape"]
                names = series_range["axisNames"]
                if (
                    not isinstance(values, list)
                    or not isinstance(shape, list)
                    or not isinstance(names, list)
                    or len(values) != len(timestamps)
                    or len(shape) != len(names)
                    or names.count("t") != 1
                    or any(size != (len(timestamps) if axis == "t" else 1) for axis, size in zip(names, shape))
                    or any(value is not None and (not isinstance(value, (int, float)) or not math.isfinite(value))
                           for value in values)
                ):
                    raise ValueError(f"Expected one scalar per timestamp for {name}")
                parameter = coverage.get("parameters", {}).get(name, {})
                symbol = parameter.get("unit", {}).get("symbol")
                if isinstance(symbol, dict):
                    symbol = symbol.get("value")
                series[name] = {
                    "values": [values[index] for index in included],
                    "units": variable["units"] or symbol,
                    "datum": variable["datum"] or parameter.get(self.datum_field) or parameter.get("datum"),
                }
        except (KeyError, TypeError, ValueError, OverflowError, AttributeError) as exc:
            raise SelectionError(f"XREDS returned an unusable CoverageJSON point series for {dataset_id}. {exc}") from exc

        return {
            "reported_coordinates": sampled,
            "timestamps": [timestamps[index] for index in included],
            "series": series,
            "level": vertical[0] if vertical else None,
            "vertical_reference": next(
                (ref.get("system") for ref in domain.get("referencing", []) if "z" in ref.get("coordinates", [])),
                None,
            ),
            "mesh_node": coverage_field(coverage, "mesh_node"),
            "interpolation_method": coverage_field(coverage, "interpolation_method"),
            "backend_reason": coverage_field(coverage, "coverage_reason"),
            "run_metadata": run_metadata(coverage),
        }
