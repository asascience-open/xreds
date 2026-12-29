import unittest

import httpx

from client import Coordinates, SelectionError, XredsClient


BASE_URL = "https://example.test/other-xpublish"
DATASET = "example"
POINT = Coordinates(lat=47.61, lon=-122.36)
START = "2026-12-28T12:00:00Z"
END = "2026-12-28T14:00:00Z"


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


class SeriesTests(unittest.TestCase):
    def client(self, timestamps, values, *, status_code=200, station_points=None):
        def handle(request):
            self.assertEqual(request.method, "GET")
            if request.url.host == "api.tidesandcurrents.noaa.gov":
                self.assertTrue(request.url.path.endswith("/9447130.json"))
                return httpx.Response(200, json={
                    "stations": [{"id": "9447130", "lat": 47.60264, "lng": -122.3393}],
                })
            if request.url.path == f"/other-xpublish/datasets/{DATASET}/dict":
                return httpx.Response(200, json={"data_vars": VARIABLES})
            self.assertEqual(request.url.path, f"/other-xpublish/datasets/{DATASET}/wms/")
            self.assertEqual(dict(request.url.params), {
                "service": "WMS", "version": "1.3.0", "request": "GetTimeseries",
                "crs": "EPSG:4326", "bbox": "-122.361,47.609,-122.359,47.611",
                "width": "3", "height": "3", "x": "1", "y": "1",
                "query_layers": "zeta", "time": f"{START}/{END}",
            })
            if status_code != 200:
                return httpx.Response(status_code, json={"detail": "Cannot sample this layer"})
            return httpx.Response(200, json={
                "type": "Coverage",
                "domain": {"axes": {
                    "t": {"values": timestamps},
                    "x": {"values": [POINT.lon]},
                    "y": {"values": [POINT.lat]},
                }},
                "ranges": {"zeta": {
                    "axisNames": ["t", "x", "y"], "shape": [len(timestamps), 1, 1], "values": values,
                }},
            })

        http = httpx.Client(transport=httpx.MockTransport(handle))
        self.addCleanup(http.close)
        return XredsClient(http, BASE_URL, station_points=station_points)

    def test_http_200_empty_is_a_distinct_result(self):
        client = self.client([], [])
        result = client.get_point_series(DATASET, ["zeta"], POINT, START, END)
        self.assertEqual(result["status"], "empty")
        self.assertEqual(result["timestamps"], [])
        self.assertEqual(result["series"]["zeta"], {"values": [], "units": "m", "datum": None})
        self.assertNotIn("metadata", result)

    def test_null_and_timestamp_preserved_with_station_mapping(self):
        timestamp = "2026-12-28T12:59:59Z"
        client = self.client([timestamp], [None], station_points={DATASET: {"9447130": POINT}})
        result = client.get_point_series(DATASET, ["zeta"], "9447130", START, END)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["timestamps"], [timestamp])
        self.assertEqual(result["series"]["zeta"]["values"], [None])
        self.assertEqual(result["requested_coordinates"], {"lat": 47.60264, "lon": -122.3393})
        self.assertEqual(result["sampled_coordinates"], POINT.model_dump())
        self.assertAlmostEqual(result["gauge_distance_m"], 1754.45, places=2)

    def test_http_error_is_not_reported_as_empty(self):
        client = self.client([], [], status_code=422)
        with self.assertRaisesRegex(SelectionError, r"HTTP 422.*Cannot sample this layer"):
            client.get_point_series(DATASET, ["zeta"], POINT, START, END)
