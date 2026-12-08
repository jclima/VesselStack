"""The Jinja conversion expressions used by `vesselstackctl ha-setup` agree with displays/conversions.py."""
import math
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ha-setup"))
sys.path.insert(0, str(ROOT / "displays"))
import catalog  # noqa: E402
import conversions  # noqa: E402
import hasetup_render as render  # noqa: E402

SAMPLES = [0.0, 0.5, 1.0, 3.7, 12.34, 101325.0, 273.15, 288.7, -4.2]
ANGLES = [0.0, 0.1, 1.5, math.pi - 0.01, math.pi, math.pi + 0.01, 2 * math.pi - 0.0001, 2 * math.pi, 7.0, -0.5, -math.pi, -3.5]


def evaluate(expression, x):
    return eval(expression, {"__builtins__": {}}, {"x": x, "pi": math.pi})   # noqa: S307 - restricted by test_expression_characters


class ExpressionTests(unittest.TestCase):
    def test_every_conversion_has_exactly_one_expression(self):
        self.assertEqual(set(render.EXPRESSIONS), set(conversions.CONVERSIONS))

    def test_expression_characters(self):
        for name, expression in list(render.EXPRESSIONS.items()) + list(render.CPU_EXPRESSIONS.items()):
            with self.subTest(conversion=name):
                self.assertRegex(expression, render.EXPRESSION_CHARS)
                self.assertNotRegex(re.sub(r"\bpi\b|\bx\b", "", expression), r"[A-Za-z_]", "only x and pi may appear as names")

    def test_expressions_match_conversions(self):
        for name, expression in render.EXPRESSIONS.items():
            values = ANGLES if name.startswith("rad->") else SAMPLES
            for value in values:
                with self.subTest(conversion=name, value=value):
                    self.assertAlmostEqual(evaluate(expression, value), conversions.CONVERSIONS[name](value), places=6)

    def test_every_quantity_conversion_is_known(self):
        for quantity, systems in catalog.QUANTITIES.items():
            for system, (convert, _unit) in systems.items():
                with self.subTest(quantity=quantity, system=system):
                    self.assertIn(convert, render.EXPRESSIONS)

    def test_rounding_and_heading_wrap_match_convert_and_round(self):
        # The sensor rounds with `round(p)` (and `| int` for whole numbers); a heading of 359.6 degrees must wrap to 0.
        for quantity, systems in catalog.QUANTITIES.items():
            for system, (convert, unit) in systems.items():
                precision = catalog._precision_for(convert, unit)
                values = [math.radians(v) for v in (0.2, 90.4, 179.7, 359.6, 359.99)] if convert.startswith("rad->") else \
                    [0.33, 1.27, 12.346, 300.7, 4.7e-3, 0.8, 5.3]   # no exact .5 ties: Jinja round() and ROUND_HALF_UP differ there
                for value in values:
                    with self.subTest(quantity=quantity, system=system, value=value):
                        number = round(evaluate(render.EXPRESSIONS[convert], value), precision)
                        if precision == 0:
                            number = int(number)
                            if convert == "rad->deg_360":
                                number %= 360
                        want = conversions.convert_and_round(convert, value, precision)
                        self.assertAlmostEqual(number, want, places=6)

    def test_cpu_temperature_expressions(self):
        self.assertEqual(round(evaluate(render.CPU_EXPRESSIONS["metric"], 51234)), 51)
        self.assertEqual(round(evaluate(render.CPU_EXPRESSIONS["us_customary"], 51234)), 124)
        self.assertEqual(round(evaluate(render.CPU_EXPRESSIONS["us_customary"], 0)), 32)

    def test_knots_and_nautical_miles_in_both_systems(self):
        for system in ("metric", "us_customary"):
            self.assertEqual(catalog.resolve_quantity("speed", system)[1], "kn")
            self.assertEqual(catalog.resolve_quantity("distance", system)[1], "nmi")

    def test_signed_degrees_template_text(self):
        text = render.jinja_number("rad->deg_signed", 0)
        self.assertIn("% 360", text)
        self.assertEqual(text, "(180 - ((180 - x * 180 / pi) % 360)) | round(0) | int")
        wrap = render.jinja_number("rad->deg_360", 0)
        self.assertTrue(wrap.endswith(") % 360"))
        self.assertRegex(render.jinja_number("K->F", 0, "v"), r"\(v - 273\.15\)")
        self.assertIsNone(re.search(r"\bx\b", render.jinja_number("K->F", 0, "v")))


if __name__ == "__main__":
    unittest.main()
