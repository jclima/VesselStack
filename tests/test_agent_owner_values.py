#!/usr/bin/env python3
"""Values in a proposed change that the owner never gave are pointed out on the chat card.  Fictional data."""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "boat-chat", ROOT / "tests", ROOT / "tests" / "fixtures", ROOT / "agent-write"):
    sys.path.insert(0, str(_path))
import agent_tools
import app
import aw_template
import test_agent_scenario_changes as scenario

NOTICE = "You did not give this value. Check it before you approve."


def payload(**changes):
    value = {"on_below": 40, "off_above": 45, "unit": "°F", "for_minutes": 10, "max_on_minutes": 120,
             "target_kind": "heater"}
    value.update(changes)
    return {key: item for key, item in value.items() if item is not None}


def missing(texts, **changes):
    """The fields that are pointed out."""
    return [field for field, _ in agent_tools.unstated_values(payload(**changes), texts)]


class Stated(unittest.TestCase):
    def test_ways_of_saying_a_value(self):
        for text in ("on below 40F, off above 45 F, after 10 minutes, at most 2 hours",
                     "below forty, above forty-five degrees, wait ten minutes, two hours at most",
                     "below 40 °F and above 45°F for 10 min, no longer than 120 minutes",
                     "below 4.4C and above 7.2 C for 10 mins, max 2 hrs",
                     "below forty five... no: below 40 above 45, 10 minutes, a hundred and twenty minutes"):
            self.assertEqual(missing([text]), [], text)

    def test_values_from_earlier_messages_count(self):
        self.assertEqual(missing(["heat below 40F after 10 minutes", "off above 45, 2h max"]), [])

    def test_hours_and_parts_of_hours(self):
        for text, minutes in (("half an hour", 30), ("an hour", 60), ("an hour and a half", 90),
                              ("one and a half hours", 90), ("1.5 hours", 90), ("2 hours 30 minutes", 150),
                              ("two hours and fifteen minutes", 135), ("one hour", 60)):
            self.assertNotIn("max_on_minutes", missing([text], max_on_minutes=minutes), text)

    def test_celsius_sensor(self):
        self.assertEqual(missing(["below 40F, above 45F, 10 minutes, 2 hours"], on_below=4.4, off_above=7.2,
                                 unit="°C"), [])

    def test_below_zero_and_other_units(self):
        self.assertNotIn("on_below", missing(["on at minus five"], on_below=-5))
        self.assertNotIn("on_below", missing(["on at -5 C"], on_below=-5, unit="°C"))
        self.assertNotIn("on_below", missing(["below 60%"], on_below=60, unit="%"))


class NotStated(unittest.TestCase):
    def test_a_number_that_means_something_else_does_not_count(self):
        for text, field, changes in (
            ("after 40 minutes", "on_below", {}),
            ("below 40C", "on_below", {}),
            ("below 40%", "on_below", {}),
            ("it draws 40 A", "on_below", {}),
            ("wait 40 seconds", "on_below", {}),
            ("use relay 40 and cabin-40 and boat_alias_40 and v40", "on_below", {}),
            ("heat from 40-45F", "on_below", {"on_below": -45}),
            ("for 2 hours", "for_minutes", {"for_minutes": 2}),
            ("2 hours 30 minutes", "max_on_minutes", {"max_on_minutes": 120}),
            ("2 hours 30 minutes", "max_on_minutes", {"max_on_minutes": 30}),
            ("1 and a half hours", "max_on_minutes", {"max_on_minutes": 60}),
            ("an hour and a half", "max_on_minutes", {"max_on_minutes": 60}),
            ("half an hour", "max_on_minutes", {"max_on_minutes": 60}),
            ("run it 120", "max_on_minutes", {}),
            ("the one in the cabin", "on_below", {"on_below": 1}),
            ("check at 40:00", "on_below", {}),
            ("add a heater automation", "off_above", {}),
        ):
            self.assertIn(field, missing([text], **changes), text)

    def test_nothing_said_points_out_every_value(self):
        self.assertEqual(missing([]), ["on_below", "off_above", "for_minutes", "max_on_minutes"])
        self.assertEqual(missing([], target_kind="other", max_on_minutes=None),
                         ["on_below", "off_above", "for_minutes"])

    def test_the_default_wait_is_called_the_default(self):
        for changes in ({"for_minutes": None}, {"for_minutes": 5}):
            line = dict(agent_tools.unstated_values(payload(**changes), []))["for_minutes"]
            self.assertIn("5 minutes", line)
            self.assertIn("default", line)
        self.assertNotIn("default", dict(agent_tools.unstated_values(payload(), []))["for_minutes"])
        self.assertNotIn("for_minutes", missing(["wait 5 minutes"], for_minutes=5))

    def test_the_default_matches_the_write_service(self):
        source = (ROOT / "agent-write" / "aw_template.py").read_text()
        self.assertIn('raw.get("for_minutes", %d)' % agent_tools.DEFAULT_FOR_MINUTES, source)

    def test_the_line_says_which_value(self):
        line = dict(agent_tools.unstated_values(payload(), []))["off_above"]
        self.assertEqual(line, "Turns off above 45 °F. " + NOTICE)


class OnTheCard(scenario.Changes):
    def card(self, message, **context):
        with self.model(self.propose(for_minutes=5), scenario.reply("anthropic", text="Proposed.")):
            _, _, experience = self.ask(message, **context)
        return experience

    def test_only_the_owners_words_count_and_the_service_card_is_unchanged(self):
        history = [{"role": "user", "content": "heat the cabin below forty"},
                   {"role": "assistant", "content": "Off above 45 F and at most 120 minutes?"}]
        experience = self.card("yes", conversation=history)
        card, = experience["proposals"]
        self.assertNotIn("unstated", card)  # said once, in the part of the card that is approved
        text = [line for line in card["lines"] if line.startswith("Boat Chat reports that you did not give:")]
        self.assertEqual(len(text), 1)
        self.assertNotIn("turn-on value", text[0])
        for words in ("the turn-off value", "the wait before it turns on", "the longest run"):
            self.assertIn(words, text[0])
        self.assertEqual(experience["followups"], [])
        self.assertNotIn("No boat readings", str(experience["evidence"]))

    def test_when_it_cannot_be_told_every_value_is_reported_as_not_given(self):
        with mock.patch.object(agent_tools, "unstated_values", side_effect=ValueError("fictional")):
            card, = self.card("below 40F, off above 45F, wait 5 minutes, at most 2 hours")["proposals"]
        text = " ".join(card["lines"])
        for words in ("the turn-on value", "the turn-off value", "the wait before it turns on", "the longest run"):
            self.assertIn(words, text)

    def test_all_stated_shows_no_notice(self):
        card, = self.card("below 40F, off above 45F, wait 5 minutes, at most 2 hours")["proposals"]
        self.assertNotIn("did not give", " ".join(card["lines"]))


if __name__ == "__main__":
    unittest.main()
