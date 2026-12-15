"""Fictional, non-positional Boat Chat bridge reading allowlist tests."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "boat-chat"))
import app


class BridgeReadingAllowlistTests(unittest.TestCase):
    def allow(self, source, value, unit):
        return app._bridge_reading(source, value, unit, set())

    def test_signal_k_and_home_assistant_battery_voltage(self):
        self.assertEqual("Battery 1 voltage: 12.6 V",
                         self.allow("electrical.batteries.house.voltage", "12.6", "V"))
        self.assertEqual("Battery 1 voltage: 12.6 V",
                         self.allow("sensor.battery_house_voltage", 12.6, "V"))
        self.assertEqual("Battery 1 voltage: 12.6 V",
                         self.allow("sensor.battery_voltage", 12.6, "V"))

    def test_requested_safe_temperature_and_binary_sources(self):
        self.assertEqual("Water temperature: 16.2 °C",
                         self.allow("sensor.water_temperature", "16.2", "°C"))
        self.assertEqual("Shore power: on",
                         self.allow("binary_sensor.shore_power_connected", "on", ""))

    def test_numeric_families_and_canonical_labels(self):
        cases = (
            ("electrical.batteries.2.current", "4.5", "A", "Battery 2 current: 4.5 A"),
            ("propulsion.engines.2.rpm", "1800", "RPM", "Engine 2 RPM: 1800 RPM"),
            ("environment.barometricPressure", "1013.2", "hPa", "Barometric pressure: 1013.2 hPa"),
            ("environment.wind.angle", "34", "°", "Wind angle: 34 °"),
            ("electrical.batteries.shunt.capacity.stateOfCharge", 34, "%", "Battery 1 state of charge: 34 %"),
            ("tanks.fuel.0.currentLevel", 68, "%", "Fuel tank 1: 68 %"),
            ("propulsion.starboard.runTime", 25, "h", "Starboard engine hours: 25 h"),
            ("propulsion.main.revolutions", 0, "RPM", "Engine 1 RPM: 0 RPM"),
            ("environment.wind.speedApparent", 3, "kn", "Wind speed: 3 kn"),
            ("environment.depth", "5.4", "m", "Depth: 5.4 m"),
            ("environment.depth.belowTransducer", "17.7", "ft", "Depth: 17.7 ft"),
            ("propulsion.port.oilPressure", "14.5", "psi", "Port engine oil pressure: 14.5 psi"),
        )
        for source, value, unit, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(expected, self.allow(source, value, unit))

    def test_unknown_units_and_unknown_sources_are_dropped(self):
        for source, value, unit in (
            ("sensor.battery", "12.6", "V"),
            ("electrical.batteries.house.voltage", "12.6", "volts"),
            ("sensor.battery_house_voltage", "NaN", "V"),
            ("sensor.battery_house_voltage", "12.6", ""),
            ("sensor.battery_house_voltage_extra", "12.6", "V"),
            ("sensor.battery_house_voltage", "Dock is clear", "V"),
        ):
            with self.subTest(source=source, value=value, unit=unit):
                self.assertIsNone(self.allow(source, value, unit))

    def test_only_fixed_binary_values_are_allowed(self):
        for value in ("on", "off", "open", "closed", "ok", "alarm", "unavailable"):
            self.assertEqual(f"Shore power: {value}",
                             self.allow("binary_sensor.shore_power_connected", value, ""))
        self.assertIsNone(self.allow("binary_sensor.shore_power_connected", "connected", ""))
        self.assertIsNone(self.allow("binary_sensor.shore_power_connected", "on", "%"))

    def test_only_angle_coordinate_values_are_dropped(self):
        # Canonical non-angle values are not locations, even when they collide
        # numerically with a known coordinate.
        self.assertEqual("Battery 1 voltage: 12.6 V",
                         app._bridge_reading("sensor.battery_house_voltage", "12.6", "V", {12.6}))
        self.assertEqual("Battery 1 voltage: 12.7 V",
                         app._bridge_reading("sensor.battery_house_voltage", "12.7", "V", {12.6}))
        self.assertIsNone(app._bridge_reading("environment.wind.angle", "12.6", "°", {12.6}))
        self.assertIsNone(app._bridge_reading("environment.wind.angle", "25.1", "°", {12.64}, raw="12.64"))

    def test_labels_and_numeric_ranges_are_bounded(self):
        self.assertEqual("Battery 2 voltage", app._bridge_label("electrical.batteries.2.voltage"))
        self.assertIsNone(app._bridge_label("electrical.batteries.99.voltage"))
        self.assertIsNone(self.allow("environment.wind.angle", "361", "°"))
        self.assertIsNone(self.allow("environment.depth", "-1", "m"))
        for source, value, unit in (
            ("propulsion.engines.1.hours", "-1", "h"),
            ("propulsion.engines.1.hours", "999000111", "h"),
            ("propulsion.engines.999.rpm", "800", "RPM"),
            ("propulsion.main.revolutions", "999000111", "RPM"),
            ("tanks.fuel.999.currentLevel", "56", "%"),
            ("sensor.battery_voltage", "999000111", "V"),
            ("sensor.battery_soc", "101", "%"),
            ("sensor.barometric_pressure", "400", "kPa"),
        ):
            with self.subTest(source=source, value=value):
                self.assertIsNone(self.allow(source, value, unit))
        self.assertEqual("Port engine oil pressure: 400 kPa",
                         self.allow("propulsion.port.oilPressure", "400", "kPa"))


if __name__ == "__main__":
    unittest.main()
