import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field

from discovery import FREE_TEXT_SCORE, candidate_standards, datum_matches, match_score, normalize, split_query


DEFAULT_BASE_URL = "https://cloud.data.ioos.us/xreds"
COOPS_STATIONS = "https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi/stations"


class SelectionError(ValueError):
    """The selected data could not be retrieved or interpreted."""


class Coordinates(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


def dataset_path(dataset_id: str) -> str:
    if not dataset_id.strip() or dataset_id in (".", "..") or "/" in dataset_id or "\\" in dataset_id:
        raise SelectionError("Use an exact dataset ID from GET /datasets.")
    return f"datasets/{quote(dataset_id, safe='')}"


def instant(value: str) -> datetime:
    pattern = r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})"
    if not re.fullmatch(pattern, value):
        raise ValueError("Expected an ISO 8601 timestamp with a UTC offset.")
    return datetime.fromisoformat(value)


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
        term, datum = split_query(query)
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
                    result.append({**variable, "score": score})
            return result

        if dataset_id is not None:
            matches = discover(dataset_id)
        else:
            with ThreadPoolExecutor(max_workers=4) as pool:
                jobs = {identifier: pool.submit(discover, identifier) for identifier in datasets}
                for identifier, job in jobs.items():
                    try:
                        matches.extend(job.result())
                    except SelectionError as exc:
                        unavailable[identifier] = str(exc)
            if unavailable and len(unavailable) == len(jobs):
                first = next(iter(unavailable.values()))
                raise SelectionError(f"XREDS variable metadata was unavailable for every dataset. {first}")

        matches.sort(key=lambda item: (-item["score"], item["dataset_id"], item["variable_id"]))
        # Vocabulary descriptions can mention related phenomena incidentally.
        if matches and matches[0]["score"] > FREE_TEXT_SCORE:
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

    def _check_depth(self, wms: str, variables: list[str], depth: float) -> None:
        has_elevation = False
        for variable in variables:
            details = self._get(wms, {
                "service": "WMS", "version": "1.3.0", "request": "GetMetadata",
                "item": "layerDetails", "layerName": variable,
            })
            if not isinstance(details, dict) or details.get("layerName") != variable:
                raise SelectionError(f"XREDS did not provide layer details for {variable}.")
            levels = details.get("elevation") or []
            if not levels:
                continue
            has_elevation = True
            try:
                bounds = [float(level) for level in levels]
                if not all(map(math.isfinite, bounds)):
                    raise ValueError()
            except (TypeError, ValueError) as exc:
                raise SelectionError(f"XREDS returned invalid elevation levels for {variable}.") from exc
            low, high = min(bounds), max(bounds)
            units = details.get("elevation_units") or "native vertical units"
            if units == "sigma" and -1 <= low <= high <= 0:
                low, high = -1, 0
            if not low <= depth <= high:
                raise SelectionError(f"Elevation {depth} is outside the range for {variable} ({low} to {high} {units}).")
        if not has_elevation:
            raise SelectionError("XREDS does not advertise an elevation axis for the selected variables.")

    def get_point_series(
        self,
        dataset_id: str,
        variables: list[str],
        location: str | Coordinates,
        start: str,
        end: str,
        depth: float | None = None,
    ) -> dict:
        try:
            if instant(start) > instant(end):
                raise ValueError()
        except (TypeError, ValueError) as exc:
            raise SelectionError("Use ISO 8601 timestamps with UTC offsets and start at or before end.") from exc
        if not variables or len(variables) != len(set(variables)) or any("," in item for item in variables):
            raise SelectionError("Supply a nonempty list of distinct native variable IDs.")
        if depth is not None and not math.isfinite(depth):
            raise SelectionError("Use a finite numeric elevation in the dataset's native vertical units.")

        raw = self._dataset_dict(dataset_id)
        missing = [name for name in variables if name not in raw["data_vars"]]
        if missing:
            raise SelectionError(f"Unknown variable IDs for {dataset_id}: {', '.join(missing)}. Use find_variables.")

        station_id = location if isinstance(location, str) else None
        requested = self._station_location(station_id) if station_id is not None else location
        mapped = self.station_points.get(dataset_id, {}).get(station_id) if station_id is not None else None
        target = mapped if mapped is not None else requested
        wms = f"{dataset_path(dataset_id)}/wms/"
        params = {
            "service": "WMS", "version": "1.3.0", "request": "GetTimeseries",
            "crs": "EPSG:4326",
            # XREDS expects longitude first for this WMS operation.
            "bbox": f"{target.lon - .001:.12g},{target.lat - .001:.12g},"
                    f"{target.lon + .001:.12g},{target.lat + .001:.12g}",
            "width": 3, "height": 3, "x": 1, "y": 1,
            "query_layers": ",".join(variables), "time": f"{start}/{end}",
        }
        if depth is not None:
            self._check_depth(wms, variables, depth)
            params["elevation"] = depth

        coverage = self._get(wms, params)
        try:
            if coverage["type"] != "Coverage":
                raise ValueError("Expected a single Coverage")
            domain = coverage["domain"]
            axes = domain["axes"]
            timestamps = axes["t"]["values"]
            if not isinstance(timestamps, list):
                raise ValueError("Invalid time axis")
            for timestamp in timestamps:
                instant(timestamp)
            [lon], [lat] = axes["x"]["values"], axes["y"]["values"]
            sampled = Coordinates(lat=lat, lon=lon)
            vertical = axes.get("z", {}).get("values", [])
            if not isinstance(vertical, list) or len(vertical) > 1 or (depth is not None and timestamps and not vertical):
                raise ValueError("Expected a single elevation")
            series = {}
            for name in variables:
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
                variable = self._variable(dataset_id, name, raw["data_vars"][name])
                parameter = coverage.get("parameters", {}).get(name, {})
                symbol = parameter.get("unit", {}).get("symbol")
                if isinstance(symbol, dict):
                    symbol = symbol.get("value")
                series[name] = {
                    "values": values,
                    "units": variable["units"] or symbol,
                    "datum": variable["datum"] or parameter.get(self.datum_field) or parameter.get("datum"),
                }
        except (KeyError, TypeError, ValueError) as exc:
            raise SelectionError(f"XREDS returned an unusable CoverageJSON point series for {dataset_id}. {exc}") from exc

        result = {
            "status": "ok" if timestamps else "empty",
            "dataset_id": dataset_id,
            "variable_ids": variables,
            "station_id": station_id,
            "requested_coordinates": requested.model_dump(),
            "sampled_coordinates": sampled.model_dump(),
            "timestamps": timestamps,
            "series": series,
        }
        if mapped is not None:
            result["gauge_distance_m"] = distance_m(requested, sampled)
        if vertical:
            result["elevation"] = {
                "requested": depth,
                "sampled": vertical[0],
                "reference": next(
                    (ref.get("system") for ref in domain.get("referencing", []) if "z" in ref.get("coordinates", [])),
                    None,
                ),
            }
        metadata = {source: fields for source, fields in (
            ("dataset", run_metadata(raw)), ("coverage", run_metadata(coverage)),
        ) if fields}
        if metadata:
            result["metadata"] = metadata
        return result
