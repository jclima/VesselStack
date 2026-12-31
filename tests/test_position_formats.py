#!/usr/bin/env python3
"""Every way common marine and Home Assistant sources write a position, both halves, on each hosted path.

All positions are made up.
"""
from __future__ import annotations

import json
import re
import unittest

from test_agent_filter_privacy import answer_only, app, registration

FORMATS = [
 ("decimal signed pair", "48.12345, -123.45678"),
 ("hemisphere after", "48.12345 N, 123.45678 W"),
 ("hemisphere before", "N48.12345, W123.45678"),
 ("hemisphere then signed", "N48.12345, -123.45678"),
 ("signed then hemisphere", "48.12345, W123.45678"),
 ("DMS", "48\u00b007'24.4\"N 123\u00b027'14.6\"W"),
 ("DMS primes", "48\u00b0 07\u2032 24.4\u2033 N, 123\u00b0 27\u2032 14.6\u2033 W"),
 ("DDM", "48\u00b0 07.407' N, 123\u00b0 27.141' W"),
 ("DDM no mark", "48 07.407 N 123 27.141 W"),
 ("comma decimals N/W", "48,12345 N, 123,45678 W"),
 ("comma decimals 3 places", "48,123 N, 123,456 W"),
 ("comma decimals pair", "48,12345; -123,45678"),
 ("NMEA fields", "4807.4070,N,12327.1410,W"),
 ("NMEA sentence", "$GPGGA,123519,4807.4070,N,12327.1410,W,1,08,0.9,545.4,M,46.9,M,,*47"),
 ("NMEA spaced", "4807.4070 N 12327.1410 W"),
 ("ordinal mark", "48\u00ba07.407'N 123\u00ba27.141'W"),
 ("ring above", "48.12345\u02da N, 123.45678\u02da W"),
 ("degree signed", "48.12345\u00b0, -123.45678\u00b0"),
 ("lat/lon labels", "lat 48.12345 lon -123.45678"),
 ("labels and words", "Latitude: 48.12345, then longitude: -123.45678"),  # public-tree: allow (made up)
 ("JSON keys", '{"latitude": 48.12345, "longitude": -123.45678}'),  # public-tree: allow (made up)
 ("JSON short keys", '{"lat":48.12345,"lng":-123.45678}'),  # public-tree: allow (made up)
 ("YAML keys", "gps_latitude: 48.12345 gps_longitude: -123.45678"),  # public-tree: allow (made up)
 ("GeoJSON", "[-123.45678, 48.12345]"),
 ("geo URI", "geo:48.12345,-123.45678;u=35"),
 ("Google q=", "https://maps.google.com/?q=48.12345,-123.45678"),
 ("Google @", "https://www.google.com/maps/@48.12345,-123.45678,15z"),
 ("Google !3d!4d", "https://www.google.com/maps/place/x/data=!3d48.12345!4d-123.45678"),
 ("OSM hash", "https://www.openstreetmap.org/#map=15/48.12345/-123.45678"),
 ("OSM mlat", "https://www.openstreetmap.org/?mlat=48.12345&mlon=-123.45678"),  # public-tree: allow (made up)
 ("Apple ll=", "https://maps.apple.com/?ll=48.12345,-123.45678"),
 ("percent comma", "https://maps.example/?q=48.12345%2C-123.45678"),
 ("plus code", "84WR4GFV+2X"),
 ("Maidenhead labelled", "grid square CN88mc"),
 ("locator labelled", "Maidenhead locator: CN88mc12"),
 ("tab separated", "48.12345\t-123.45678"),
 ("two lines", "48.12345,\n-123.45678"),
 ("labelled two lines", "Lat: 48.12345\nLon: -123.45678"),  # public-tree: allow (made up)
 ("two lines, no comma", "48.12345\n-123.45678"),
 ("two CRLF lines", "48.12345\r\n-123.45678"),
 ("column of labels", "Latitude\n48.12345\nLongitude\n-123.45678"),
 ("column of short labels", "lat\r\n48.12345\r\nlon\r\n-123.45678"),
 ("hemisphere then signed, two lines", "N48.12345,\n-123.45678"),
 ("degree signed, two lines", "48.12345\u00b0\n-123.45678\u00b0"),
 ("after a list", "3,14,48.12345,-123.45678"),
 ("after a waypoint number", "Waypoint 3\n48.12345\n-123.45678"),
 ("after a waypoint number, one line", "Waypoint 3 48.12345 -123.45678"),
 ("low precision, comma", "48.12,123.45"),
 ("map !1d!2d", "https://www.google.com/maps/dir//x/data=!1d-123.45678!2d48.12345"),
 ("three-digit west longitude alone", "123,456 W"),
 ("map !3d!4d reversed", "https://maps.example/x!4d-123.45678!3d48.12345"),
 ("two decimals, one line, no comma", "48.12N 123.46W"),
 ("marinetraffic link", "https://www.marinetraffic.com/en/ais/home/centerx:-123.45678/centery:48.12345/zoom:12"),
 ("marinetraffic link, one decimal", "https://www.marinetraffic.com/en/ais/home/centerx:-123.5/centery:48.1"),
 ("Bing cp", "https://bing.com/maps?cp=48.12345~-123.45678&lvl=12"),
 ("Bing cp encoded", "https://www.bing.com/maps?cp=48.12345%7E-123.45678"),
 ("sentence", "Our latitude is 48.12345 and longitude is -123.45678 tonight"),  # public-tree: allow (made up)
]
SECRETS = ["48.12", "48,12", "123.45", "123,45", "07'24", "07\u2032 24", "27'14", "27\u2032 14", "07.407", "27.141", "4807.4", "12327.1",
           "4GFV", "CN88",
           "123.46", "123.5", "48.1", "48-07", "123-27"]
ORDINARY = ["1,200 W", "Solar 1,200 W and load 9,999 W", "wind 12.5 kn at 247\u00b0", "wind 247 deg, 12.5 kn",
            "fuel tank 1: 45.5 %, tank 2: 38.2 %", "tyres 205/55 R16 and 235/75R15", "gear ratio 2.04:1",
            "12.6 V, 4.2 A, 53.1 W", "depth 3.2 m, speed 5.1 kn", "water 18.5 \u00b0C north of the pier", "PGN 127488, 130306",
            "locator beacon AB12 serviced", "engine hours 1234.5 S/N 12345.6", "part 4807.4070 in stock", "heading 123.45, COG 124.10",
            "48.1 N of force", "[1,2]", "battery 1,250 Wh, 3,500 W inverter",
            "[location withheld] at 12.6 V and 1,200 W",
            "1234.5 W", "1234.5 E", "meter 1234.5 W and 2345.6 E",
            "row 3 14 15\nrow 92 65 35", "1.5 2.5 3.5", "12.5\n13.0\n13.6\n14.1", "engine hours 1234.5",
            "step N 2.5", "label N 2.5 of 7", "ran 12.5 s, 24.1 W", "every 3-5 s, 10-15 W",
            "Solar 1234.56 W", "1025.50 s", "range 10-12 W", "10-12.5 W",
            "wind W 10-15 kn", "N 12-15 kts by evening", "backup-2024-10-12-13-45.log", "step 3-12 NW", "Waypoint 3\nfuel 45.5 %", "page 4807.4", "!1d and !2d"]
# Hidden on purpose although it may not be a position: short lists, which 0.22.0 hid too, and from 10,000
# up "12,345 W", which reads as a longitude.
OVER_HIDDEN = ["[1,2.5]", "[1,2,3]", "1,2,3", "[1.5,2]", "3,14,15,9", "12,345 W", "Solar 1,200 W and load 12,345 W", "122,345 W"]
# Each way of writing the two halves (latitude, longitude): every one is tried in both orders, on one line
# and on the next.  A half with a label or a hemisphere takes a bare signed partner with it.
HALVES = [
 ("bare signed", "+48.12345", "-123.45678"),
 ("labelled", "lat 48.12345", "lon -123.45678"),  # public-tree: allow (made up)
 ("label and bare", "lat 48.12345", "-123.45678"),  # public-tree: allow (made up)
 ("bare and label", "+48.12345", "lon -123.45678"),  # public-tree: allow (made up)
 ("hemisphere after", "48.12345 N", "123.45678 W"),
 ("hemisphere before", "N48.12345", "W123.45678"),
 ("hemisphere and bare", "48.12345 N", "-123.45678"),
 ("hemisphere before and bare", "N48.12345", "-123.45678"),
 ("bare and hemisphere", "+48.12345", "123.45678 W"),
 ("bare and hemisphere before", "+48.12345", "W123.45678"),
 ("DMS", "48\u00b007'24.4\"N", "123\u00b027'14.6\"W"),
 ("DDM", "48\u00b0 07.407' N", "123\u00b0 27.141' W"),
 ("DDM no mark", "48 07.407 N", "123 27.141 W"),
 ("NMEA one decimal", "4807.4 N", "12327.1 W"),
 ("NMEA comma", "4807.4,N", "12327.1,W"),
 ("NMEA hemisphere first", "N 4807.4", "W 12327.1"),
 ("NMEA hemisphere first, joined", "N4807.40", "W12327.10"),
 ("two decimals, hemisphere after", "48.12 N", "123.46 W"),
 ("two decimals, hemisphere first", "N 48.12", "W 123.46"),
 ("two decimals, hemisphere joined", "N48.12", "W123.46"),
 ("dashed minutes", "48-07.4N", "123-27.4W"),
 ("dashed seconds", "48-07-24N", "123-27-24W"),
 ("XML", "<latitude>48.12345</latitude>", "<longitude>-123.45678</longitude>"),
 ("XML degrees", "<LatitudeDegrees>48.12345</LatitudeDegrees>", "<LongitudeDegrees>-123.45678</LongitudeDegrees>"),
 ("is", "latitude is 48.12345", "longitude is -123.45678"),
 ("of", "latitude of 48.12345", "longitude of -123.45678"),
 ("at", "latitude at 48.12345", "longitude at -123.45678"),
 ("parentheses", "latitude (48.12345)", "longitude (-123.45678)"),
]
for style, latitude, longitude in HALVES:
    for order, first, second in (("", latitude, longitude), (" reversed", longitude, latitude)):
        for where, between in (("", ", "), (" spaced", " "), (" next line", "\n"), (" comma, next line", ",\r\n")):
            FORMATS.append((style + order + where, first + between + second))
# The table again with longitudes of one and two degree digits, in every format that writes one.
_LONGITUDE = re.compile(r"(?<![\d.])123(?=[.,\u00b0\u00ba\u02da-]|27[.,]| 27[. ])")
SHORTER_SECRETS = ["45678", "45.46", "{d}.46", "{d},456", "{d}.5/", "{d}\u00b027", "{d}\u00ba27", "{d} 27",
                   "{d}-27", "{d}27."]
SHORTER = [(f"{name}, {len(d)}-digit longitude", _LONGITUDE.sub(d, text), d)
           for d in ("7", "75") for name, text in FORMATS if _LONGITUDE.search(text)
           # "7,456 W" alone is read as power, an accepted limit.
           if not (d == "7" and name == "three-digit west longitude alone")]
def message(text):
    return "note: " + text


class FormatTests(registration.Registered):
    def assert_gone(self, name, clean):
        for secret in SECRETS:
            self.assertNotIn(secret, clean, f"{name}: {clean!r}")

    def test_both_halves_go_from_text_tool_results_documents_and_the_first_filter(self):
        with registration.sources():
            seed = app._agent_seed()
            seed = {**seed, "coordinates": set()}  # the formats alone, without the boat's own position
            for name, text in FORMATS:
                self.assert_gone(name, app._agent_scrub_text(text, seed, False, guard=app._agent_guard_lines))
                self.assert_gone(name, app._agent_scrub_text(message(text), seed, False))
                self.assert_gone(name, app.redact_coordinates(text))
                self.assert_gone(name, app._hosted_doc_text(message(text), seed, False))
                self.assert_gone(name, app.minimized_context("x", {"note": message(text)})["note"])
                result = app._agent_cloud_filter("x", {"summary": message(text), "data": {"note": message(text)}}, False)
                self.assert_gone(name, json.dumps(result, ensure_ascii=False).replace("\\u00b0", "\u00b0"))

    def test_shorter_longitudes_go_too(self):
        with registration.sources():
            seed = {**app._agent_seed(), "coordinates": set()}
            for name, text, degrees in SHORTER:
                for clean in (app._agent_scrub_text(message(text), seed, False), app.redact_coordinates(text),
                              app._hosted_doc_text(message(text), seed, False),
                              app.minimized_context("x", {"note": message(text)})["note"],
                              app._agent_scrub_text(text, seed, False, guard=app._agent_guard_lines),
                              app._agent_cloud_filter("x", {"data": {"note": message(text)}}, False)["data"]["note"]):
                    for secret in SHORTER_SECRETS:
                        self.assertNotIn(secret.format(d=degrees), clean, f"{name}: {clean!r}")

    def test_ordinary_readings_stay(self):
        with registration.sources():
            seed = {**app._agent_seed(), "coordinates": set()}  # "12,345 W" is not this boat's longitude here
            for text in ORDINARY:
                # As in 0.22.0, the first filter takes "1,200 W" for a position, and nothing but the reading.
                self.assertEqual(re.sub(r"\d,\d{3} W\b", "[location withheld]", text), app.redact_coordinates(text))
                self.assertEqual(text, app._agent_scrub_text(text, seed, False))


    def test_documented_over_hiding(self):
        with registration.sources():
            seed = {**app._agent_seed(), "coordinates": set()}
            for text in OVER_HIDDEN:
                self.assertIn("[location withheld]", app.redact_coordinates(text))
                self.assertIn("[location withheld]", app._agent_scrub_text(text, seed, False))


class AnswerFormatTests(answer_only.Base):
    def test_no_hosted_provider_is_sent_either_half(self):
        self.boat()
        for name, text in FORMATS + [(name, text) for name, text, _degrees in SHORTER]:
            ctx = answer_only.context(conversation=[{"role": "user", "content": message(text)}],
                                      local_docs=[{"path": "log.md", "title": "Log", "excerpt": message(text)}])
            providers = answer_only.HOSTED if name in ("hemisphere then signed", "comma decimals 3 places") else ["openai"]
            for provider in providers:
                with self.subTest(name=name, provider=provider):
                    sent = self.ask(provider, json.loads(json.dumps(ctx)), message=message(text))
                    for secret in SECRETS + ["45678"]:
                        self.assertNotIn(secret, sent.replace("\\u00b0", "\u00b0"), secret)


if __name__ == "__main__":
    unittest.main()
