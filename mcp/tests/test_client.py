import unittest
from datetime import UTC, datetime
from unittest.mock import patch

import httpx

from client import Coordinates, SelectionError, XredsClient
from selection import RelativeWindow


BASE_URL = "https://example.test/other-xpublish"
DATASET = "example"
POINT = Coordinates(lat=47.61, lon=-122.36)
START = "2026-12-28T12:00:00Z"
END = "2026-12-28T14:00:00Z"
MIDDLE = "2026-12-28T12:59:59Z"
REFERENCE = {"type": "VerticalCRS", "cs": {"csAxes": [{"name": "ocean_sigma_coordinate", "direction": "up", "unit": "sigma"}]}}


def variable(label, standard_name=None, **attrs):
    return {
        "dims": ["time", "node"],
        "attrs": {"long_name": label, "standard_name": standard_name, "units": "m", **attrs},
    }


WATER_LEVEL = "sea_surface_height_above_geoid"
VARIABLES = {
    "zeta": variable("Water Surface Elevation", WATER_LEVEL),
    "zeta_mllw": variable("Water Surface Elevation", WATER_LEVEL, datum="mllw"),
    "looks_like_mllw": variable("Water Surface Elevation", WATER_LEVEL, datum="msl"),
    "other": variable("Water Surface Elevation", WATER_LEVEL, reference_datum="MLLW", datum="msl"),
    "local": variable("Harbor anomaly"),
    "t": variable("Model tracer", "sea_water_temperature", units="degrees_C"),
}


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.paths = []

        def handle(request):
            self.assertEqual(request.method, "GET")
            path = request.url.path
            self.paths.append(path)
            if path == "/other-xpublish/datasets":
                return httpx.Response(200, json=[DATASET, "second"])
            if path == f"/other-xpublish/datasets/{DATASET}/dict":
                return httpx.Response(200, json={"data_vars": VARIABLES})
            if path == "/other-xpublish/datasets/second/dict":
                return httpx.Response(200, json={"data_vars": {"ssh": VARIABLES["zeta"]}})
            self.fail(f"Unexpected request {request.url}")

        self.http = httpx.Client(transport=httpx.MockTransport(handle))
        self.addCleanup(self.http.close)
        self.client = XredsClient(self.http, BASE_URL, datum_field="reference_datum")

    def test_ambiguous_catalog_discovery_keeps_multiple_matches(self):
        matches = self.client.find_variables("water level")["matches"]
        ids = {(match["dataset_id"], match["variable_id"]) for match in matches}
        self.assertIn((DATASET, "zeta"), ids)
        self.assertIn((DATASET, "zeta_mllw"), ids)
        self.assertIn(("second", "ssh"), ids)
        self.assertCountEqual(self.paths, [
            "/other-xpublish/datasets",
            f"/other-xpublish/datasets/{DATASET}/dict",
            "/other-xpublish/datasets/second/dict",
        ])

    def test_explicit_datum_requires_matching_metadata(self):
        result = self.client.find_variables("water level in MLLW", DATASET)
        self.assertEqual(result["datum_qualifier"], "mllw")
        self.assertEqual(
            [(match["variable_id"], match["datum"]) for match in result["matches"]],
            [("other", "MLLW"), ("zeta_mllw", "mllw")],
        )
        self.assertEqual(self.paths, [f"/other-xpublish/datasets/{DATASET}/dict"])

    def test_local_name_native_id_and_vocabulary_expansion(self):
        for query, name in (
            ("Harbor anomaly", "local"),
            ("zeta_mllw", "zeta_mllw"),
            ("water temperature", "t"),
        ):
            with self.subTest(query=query):
                self.assertEqual(self.client.find_variables(query, DATASET)["matches"][0]["variable_id"], name)


def point_coverage(timestamps, values, *, variable="zeta", level=None, metadata=None):
    domain = {"axes": {
        "t": {"values": timestamps}, "x": {"values": [POINT.lon]}, "y": {"values": [POINT.lat]},
    }}
    if level is not None:
        domain["axes"]["z"] = {"values": [level]}
        domain["referencing"] = [{"coordinates": ["z"], "system": REFERENCE}]
    return {
        "type": "Coverage",
        "domain": domain,
        "metadata": metadata or {},
        "ranges": {variable: {"axisNames": ["t", "x", "y"], "shape": [len(timestamps), 1, 1], "values": values}},
    }


class DatasetDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.stations = []
        catalog = ["no-metadata", "outside", "no-times", "matches", "no-depth", "missing-layer", "wrong-datum"]

        def handle(request):
            path = request.url.path
            if request.url.host == "api.tidesandcurrents.noaa.gov":
                self.stations.append(path)
                return httpx.Response(200, json={"stations": [{"id": "9447130", "lat": 47.60264, "lng": -122.3393}]})
            if path == "/other-xpublish/datasets":
                return httpx.Response(200, json=catalog)
            _, _, dataset, operation, *_ = path.strip("/").split("/")
            if operation == "dict":
                if dataset == "no-metadata":
                    return httpx.Response(503)
                datum = "msl" if dataset == "wrong-datum" else "mllw"
                return httpx.Response(200, json={"data_vars": {"zeta": variable("Water Surface Elevation", WATER_LEVEL, datum=datum)}})
            if operation == "subset_support":
                return httpx.Response(200, json={"min_time": START, "max_time": END})
            self.assertEqual(request.url.params["request"], "GetMetadata")
            if dataset == "missing-layer":
                return httpx.Response(503)
            return httpx.Response(200, json={
                "layerName": "zeta",
                "bbox": [-100, 40, -90, 52] if dataset == "outside" else [-129, 44, -121, 52],
                "timesteps": [] if dataset == "no-times" else [START, MIDDLE, END],
                "elevation": None if dataset == "no-depth" else [-0.06, -0.01581],
                "elevation_positive": "up", "elevation_units": "sigma",
            })

        http = self.enterContext(httpx.Client(transport=httpx.MockTransport(handle)))
        self.client = XredsClient(http, BASE_URL, station_points={"matches": {"9447130": POINT}})

    def test_dataset_order_and_evidence(self):
        result = self.client.find_datasets("water level", "9447130", START, END, datum="MLLW", vertical="surface")
        indexed = {entry["dataset_id"]: entry for entry in result["candidates"]}
        self.assertEqual(list(indexed)[:2], ["matches", "missing-layer"])
        self.assertNotIn("wrong-datum", indexed)
        self.assertIn("no-metadata", result["unavailable_datasets"])
        self.assertEqual(len(self.stations), 1)
        candidate = indexed["matches"]
        self.assertEqual(candidate["coverage_status"], "unknown")
        self.assertEqual(candidate["variable_ids"], ["zeta"])
        self.assertTrue(candidate["station_mapping_used"])
        self.assertEqual(candidate["wms_query_coordinates"], POINT.model_dump())
        match = candidate["variables"][0]
        self.assertEqual(match["available_time_range"], {"start": START, "end": END})
        self.assertEqual(match["vertical_selections"]["surface"], -0.01581)
        self.assertEqual(indexed["outside"]["variables"][0]["reason"], "out_of_domain")
        self.assertEqual(indexed["no-times"]["variables"][0]["reason"], "no_samples_in_window")
        missing = indexed["missing-layer"]["variables"][0]
        self.assertEqual(missing["coverage_status"], "unknown")
        self.assertEqual(missing["time_range_source"], "dataset")
        self.assertIn("vertical_selections", missing["unavailable_metadata"])
        self.assertIn("wms_timesteps", missing["unavailable_metadata"])

    def test_latest_window_and_rejection_of_numeric_depth_in_surface_only_layer(self):
        latest = RelativeWindow(hours=1, end_at="latest")
        result = self.client.find_datasets("zeta", POINT, relative_window=latest, depth=-0.05, dataset_id="no-depth")
        layer = result["candidates"][0]["variables"][0]
        self.assertEqual(layer["reason"], "unsupported_vertical")
        self.assertEqual(layer["requested_time_range"], {"start": "2026-12-28T13:00:00Z", "end": END})

    def test_yorktown_temperature_discovery_screens_location_before_pruning(self):
        potential_temperature = "sea_water_potential_temperature"
        salinity = "sea_water_salinity"
        cbofs_variables = {
            "temp": variable("Temperature", potential_temperature, units="degrees_C"),
            "salinity": variable("Salinity", salinity),
        }
        datasets = {
            "sscofs_zarr3": {"temp": variable("Sea water temperature", "sea_water_temperature")},
            "cbofs_zarr3": cbofs_variables,
            "chesapeake-other": {"sst": variable("Subskin temperature", "sea_surface_subskin_temperature")},
        }
        yorktown = Coordinates(lat=37.23, lon=-76.48)

        def handle(request):
            path = request.url.path
            if path == "/other-xpublish/datasets":
                return httpx.Response(200, json=list(datasets))
            _, _, dataset, operation = path.strip("/").split("/")
            if operation == "dict":
                return httpx.Response(200, json={"data_vars": datasets[dataset]})
            self.assertEqual(request.url.params["request"], "GetMetadata")
            layer = request.url.params["layerName"]
            self.assertIn(layer, datasets[dataset])
            bounds = [-129, 44, -121, 52] if dataset == "sscofs_zarr3" else [-77, 36, -75, 39]
            return httpx.Response(200, json={"layerName": layer, "bbox": bounds, "timesteps": [START, END]})

        http = self.enterContext(httpx.Client(transport=httpx.MockTransport(handle)))
        client = XredsClient(http, BASE_URL)
        with patch("client.candidate_standards", return_value={
            potential_temperature: 40, salinity: 40, "sea_surface_subskin_temperature": 40,
        }):
            results = client.find_datasets("sea water temperature", yorktown, START, END)["candidates"]
            self.assertEqual([item["dataset_id"] for item in results], ["cbofs_zarr3", "sscofs_zarr3"])
            self.assertEqual(results[0]["variable_ids"], ["temp"])
            match = results[0]["variables"][0]
            self.assertEqual(match["standard_name"], potential_temperature)
            self.assertEqual(match["match_type"], "related_standard_name")
            self.assertEqual(match["spatial_status"], "within_bounds")
            self.assertEqual(results[1]["variables"][0]["reason"], "out_of_domain")

            del datasets["cbofs_zarr3"]
            results = client.find_datasets("sea water temperature", yorktown, START, END)["candidates"]
            self.assertEqual([item["dataset_id"] for item in results], ["chesapeake-other", "sscofs_zarr3"])
            self.assertEqual(results[0]["variable_ids"], ["sst"])
            self.assertEqual(results[0]["variables"][0]["score"], 40)
            self.assertEqual([match["dataset_id"] for match in client.find_variables("sea water temperature")["matches"]],
                             ["sscofs_zarr3"])


class SeriesTests(unittest.TestCase):
    def client(self, timestamps, values, *, status_code=200, station_points=None,
               details=None, level=None, metadata=None, window=(START, END), elevation=None, variable="zeta",
               fallback=None):
        def handle(request):
            self.assertEqual(request.method, "GET")
            if request.url.host == "api.tidesandcurrents.noaa.gov":
                self.assertTrue(request.url.path.endswith("/9447130.json"))
                return httpx.Response(200, json={
                    "stations": [{"id": "9447130", "lat": 47.60264, "lng": -122.3393}],
                })
            if request.url.path == f"/other-xpublish/datasets/{DATASET}/dict":
                return httpx.Response(200, json={"data_vars": VARIABLES})
            if request.url.path == f"/other-xpublish/datasets/{DATASET}/subset_support/time_range":
                return httpx.Response(200, json=fallback) if fallback else httpx.Response(404)
            self.assertEqual(request.url.path, f"/other-xpublish/datasets/{DATASET}/wms/")
            if request.url.params["request"] == "GetMetadata":
                self.assertEqual(request.url.params["layerName"], variable)
                return httpx.Response(200, json={"layerName": variable, **(details or {})})
            self.assertEqual(dict(request.url.params), {
                "service": "WMS", "version": "1.3.0", "request": "GetTimeseries",
                "crs": "EPSG:4326", "bbox": "-122.361,47.609,-122.359,47.611",
                "width": "3", "height": "3", "x": "1", "y": "1",
                "query_layers": variable, "time": "/".join(window),
                **({"elevation": str(elevation)} if elevation is not None else {}),
            })
            if status_code != 200:
                return httpx.Response(status_code, json={"detail": "Cannot sample this layer"})
            return httpx.Response(200, json=point_coverage(
                timestamps, values, variable=variable, level=level, metadata=metadata,
            ))

        http = httpx.Client(transport=httpx.MockTransport(handle))
        self.addCleanup(http.close)
        return XredsClient(http, BASE_URL, station_points=station_points)

    def test_http_200_empty_is_a_distinct_result(self):
        client = self.client([], [])
        result = client.get_point_series(DATASET, ["zeta"], POINT, START, END)
        self.assertEqual(result["status"], "empty")
        self.assertEqual(result["reason"], "unknown")
        self.assertEqual(result["requested_time_range"], {"start": START, "end": END})
        self.assertIsNone(result["returned_time_range"])
        self.assertEqual(result["timestamps"], [])
        self.assertEqual(result["future_timestamps"], [])
        self.assertEqual(result["series"]["zeta"], {"values": [], "units": "m", "datum": None})
        self.assertNotIn("metadata", result)

    def test_null_and_timestamp_preserved_with_station_mapping(self):
        client = self.client([MIDDLE], [None], station_points={DATASET: {"9447130": POINT}},
                             metadata={"mesh_node": {"id": 23}, "interpolation_method": "nearest_node"})
        result = client.get_point_series(DATASET, ["zeta"], "9447130", START, END)
        self.assertEqual((result["status"], result["reason"]), ("partial", "partial_coverage"))
        self.assertEqual(result["timestamps"], [MIDDLE])
        self.assertEqual(result["series"]["zeta"]["values"], [None])
        self.assertEqual(result["requested_coordinates"], {"lat": 47.60264, "lon": -122.3393})
        self.assertEqual(result["wms_query_coordinates"], POINT.model_dump())
        self.assertTrue(result["station_mapping_used"])
        self.assertEqual(result["sampled_coordinates"], POINT.model_dump())
        self.assertEqual(result["mesh_node"], {"id": 23})
        self.assertEqual(result["interpolation_method"], "nearest_node")
        self.assertAlmostEqual(result["gauge_distance_m"], 1754.45, places=2)

    def test_http_error_is_not_reported_as_empty(self):
        client = self.client([], [], status_code=422)
        with self.assertRaisesRegex(SelectionError, r"HTTP 422.*Cannot sample this layer"):
            client.get_point_series(DATASET, ["zeta"], POINT, START, END)

    def test_empty_reasons_use_only_known_coverage(self):
        for details, metadata, expected in (
            ({"bbox": [-100, 42, -90, 49]}, None, "out_of_domain"),
            ({}, {"coverage_reason": "out_of_domain"}, "out_of_domain"),
            ({"timesteps": ["2026-12-28T10:00:00Z", "2026-12-28T16:00:00Z"]}, None, "no_samples_in_window"),
            ({"bbox": [-129, 44, -121, 52], "timesteps": [MIDDLE]}, None, "unknown"),
        ):
            with self.subTest(reason=expected):
                client = self.client([], [], details=details, metadata=metadata)
                self.assertEqual(client.get_point_series(DATASET, ["zeta"], POINT, START, END)["reason"], expected)

    def test_partial_when_advertised_sample_missing(self):
        client = self.client([START, END], [1.0, 2.0], details={"timesteps": [START, MIDDLE, END]})
        result = client.get_point_series(DATASET, ["zeta"], POINT, START, END)
        self.assertEqual((result["status"], result["reason"]), ("partial", "partial_coverage"))
        self.assertEqual(result["returned_time_range"], {"start": START, "end": END})
        self.assertFalse(result["station_mapping_used"])
        self.assertIsNone(result["mesh_node"])

    def test_nearest_sample_outside_instant_is_excluded(self):
        client = self.client([MIDDLE], [1.0], details={"timesteps": [MIDDLE]}, window=(START, START))
        result = client.get_point_series(DATASET, ["zeta"], POINT, START, START)
        self.assertEqual((result["status"], result["reason"]), ("empty", "no_samples_in_window"))
        self.assertEqual(result["series"]["zeta"]["values"], [])

    def test_surface_and_native_depth(self):
        details = {"elevation": [-0.6, -0.06, -0.01581], "elevation_positive": "up", "elevation_units": "sigma"}
        for selection, request, level in (({"vertical": "surface"}, -0.01581, -0.01581), ({"depth": -0.05}, -0.05, -0.06)):
            with self.subTest(selection=selection):
                client = self.client([MIDDLE], [14.5], details=details, level=level, elevation=request, variable="t")
                result = client.get_point_series(DATASET, ["t"], POINT, START, END, **selection)
                self.assertEqual(result["elevation"]["sampled"], level)
                self.assertEqual(result["elevation"]["reference"], REFERENCE)
        with self.assertRaisesRegex(SelectionError, "outside the supported range"):
            self.client([], [], details=details).get_point_series(DATASET, ["zeta"], POINT, START, END, depth=-1.5)

    def test_surface_with_positive_down_and_without_vertical_axis(self):
        client = self.client([MIDDLE], [2.0], details={"elevation": [100, 5, 30], "elevation_positive": "down"},
                             elevation=5.0, level=5.0)
        self.assertEqual(client.get_point_series(DATASET, ["zeta"], POINT, START, END, vertical="surface")["elevation"]["sampled"], 5)
        client = self.client([MIDDLE], [2.0], details={"elevation": None})
        result = client.get_point_series(DATASET, ["zeta"], POINT, START, END, vertical="surface")
        self.assertEqual(result["elevation"], {"requested": "surface", "requested_model_level": None, "sampled": None, "reference": None})

    def test_relative_now_and_latest_resolve_to_utc(self):
        now = datetime(2026, 12, 29, 14, tzinfo=UTC)
        with patch("client.datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            for mode, window in (("now", (END, "2026-12-29T14:00:00Z")), ("latest", ("2026-12-27T14:00:00Z", END))):
                with self.subTest(mode=mode):
                    client = self.client([END], [2.0], details={"timesteps": [START, MIDDLE, END]}, window=window)
                    result = client.get_point_series(DATASET, ["zeta"], POINT, relative_window=RelativeWindow(hours=24, end_at=mode))
                    self.assertEqual(result["requested_time_range"], dict(zip(("start", "end"), window)))
                    self.assertEqual(result["time_anchor"], {"mode": mode, "timestamp": window[1]})
                    self.assertEqual(result["future_timestamps"], [])
                    self.assertEqual(result["status"], "partial")

    def test_future_timestamps_in_mixed_window_preserve_source_times(self):
        start = "2026-12-30T12:00:00Z"
        now = "2026-12-31T12:00:00Z"
        end = "2027-01-02T12:00:00Z"
        future = "2027-01-02T04:00:00-08:00"
        timestamps = [start, now, future]
        values = [9.0, 10.0, 11.0]
        for selection, mode in (({"relative_window": RelativeWindow(hours=72, end_at="latest")}, "latest"),
                                ({"start": start, "end": future}, "explicit")):
            with self.subTest(mode=mode), patch("client.datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime(2026, 12, 31, 12, tzinfo=UTC)
                client = self.client(timestamps, values, details={"timesteps": timestamps}, window=(start, end))
                result = client.get_point_series(DATASET, ["zeta"], POINT, **selection)
                clock.now.assert_called_once_with(UTC)
                self.assertEqual(result["request_time"], now)
                self.assertEqual(result["time_anchor"], {"mode": mode, "timestamp": end})
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["timestamps"], timestamps)
                self.assertEqual(result["future_timestamps"], [future])
                self.assertEqual(result["series"]["zeta"]["values"], values)

    def test_latest_can_use_dataset_range_and_rejects_missing_metadata(self):
        relative = RelativeWindow(hours=2, end_at="latest")
        client = self.client([MIDDLE], [2.0], fallback={"min_time": START, "max_time": END})
        self.assertEqual(client.get_point_series(DATASET, ["zeta"], POINT, relative_window=relative)["requested_time_range"],
                         {"start": START, "end": END})
        with self.assertRaisesRegex(SelectionError, "latest model time is unavailable"):
            self.client([], []).get_point_series(DATASET, ["zeta"], POINT, relative_window=relative)
        with self.assertRaisesRegex(SelectionError, "either start and end or relative_window"):
            client.get_point_series(DATASET, ["zeta"], POINT, START, END, relative_window=relative)
        self.assertEqual(client.get_point_series(DATASET, ["zeta"], POINT, "2026-12-28T04:00:00-08:00", END)["requested_time_range"]["start"], START)
