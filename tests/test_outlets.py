#!/usr/bin/env python3
"""Matter plug parsing (intents/outlets.py) and the delayed-switch executor.

Run: python3 tests/test_outlets.py   (also works under pytest)
"""

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from antigua_core.intents import outlets as intent
from antigua_core.intents.outlets import parse_outlet_request as parse
from antigua_core.outlets import Outlets
from antigua_core.skills.outlets import status_reply


def test_tree_plugs_bundled():
    both = [intent.TREE, intent.TREE_LIGHTS]
    assert parse("turn on the tree")[1] == both
    assert parse("turn off the christmas tree lights")[1] == both
    assert parse("turn on the built in lights")[1] == [intent.TREE_LIGHTS]
    assert parse("turn off the tree plug")[1] == [intent.TREE]


def test_gang_pairs_switch_together():
    assert parse("turn off the front yard lights")[1] == intent.FRONT_YARD
    assert parse("turn on the lights outside")[1] == intent.FRONT_YARD + intent.BACK_YARD


def test_bare_christmas_lights_asks():
    assert parse("Turn off the Christmas lights.")[0] == "which"
    assert parse("turn off all the christmas lights")[1] == intent.ALL
    assert parse("turn everything off")[1] == intent.ALL
    assert parse("are the christmas lights on")[0] == "status"
    assert parse("turn off the christmas tree")[1] == [intent.TREE, intent.TREE_LIGHTS]


def test_delay_and_status():
    assert parse("turn off the tree in 30 minutes")[3] == (False, 1800)
    assert parse("turn off the garlands in an hour")[3] == (False, 3600)
    assert parse("turn on the fridge lights in half an hour")[3] == (True, 1800)
    assert parse("are the christmas lights on?")[0] == "status"


def test_not_a_command():
    assert parse("the tree looks great this year") is None
    assert parse("what is a christmas tree") is None
    assert parse("turn off the lights") is None   # Govee's


def test_learned_plug():
    intent.learn({"switch.office_heater": "Office Heater", intent.TREE: "Living Room Christmas Tree"})
    try:
        assert parse("turn on the office heater")[1] == ["switch.office_heater"]
        assert intent.name_of("switch.office_heater") == "the office heater"
    finally:
        intent.learn({})


def test_dining_room_names():
    both = [intent.TREE, intent.TREE_LIGHTS]
    assert parse("turn on the dining room christmas tree")[1] == both
    assert parse("turn off the dining room christmas lights")[1] == both
    assert parse("turn on the dining room built in christmas tree lights")[1] == [intent.TREE_LIGHTS]
    assert parse("turn on the living room christmas lights")[1] == [intent.STAIR_GARLAND]
    assert parse("turn on the dining room lights") is None   # Govee's


def test_renamed_and_new_plugs_by_ha_name():
    intent.learn({
        intent.FRIDGE: "Pantry Lights",                       # renamed in HA
        "switch.porch_a_switch_1": "Porch Arch Switch (1)",   # new 2-gang plug
        "switch.porch_a_switch_2": "Porch Arch Switch (2)",
    })
    try:
        assert parse("turn on the pantry lights")[1] == [intent.FRIDGE]
        assert parse("turn on the pantry lights")[2] == "the fridge lights"
        assert parse("turn off the porch arch")[1] == ["switch.porch_a_switch_1", "switch.porch_a_switch_2"]
        assert parse("turn on the tree")[1] == [intent.TREE, intent.TREE_LIGHTS]   # curated still wins
    finally:
        intent.learn({})


class _HA:
    def __init__(self):
        self.calls = []
        self.fired = threading.Event()

    def call(self, domain, service, entity_id, **_):
        self.calls.append((service, entity_id))
        self.fired.set()


def test_newer_command_cancels_pending():
    ha = _HA()
    o = Outlets(ha)
    o.later([intent.TREE], False, 60)
    o.set([intent.TREE], True)
    assert not o._pending and ha.calls == [("turn_on", [intent.TREE])]
    ha.fired.clear()
    o.later([intent.TREE], False, 0.01)
    assert ha.fired.wait(2) and ha.calls[-1] == ("turn_off", [intent.TREE])


def test_status_names_the_plugs_that_are_on():
    a, b, c = "switch.porch", "switch.mantle", "switch.window"
    intent.learn({a: "porch", b: "mantle", c: "window"})
    lights = "the Christmas lights"
    on, off = {a: "on", b: "on", c: "on"}, {a: "off", b: "off", c: "off"}
    assert status_reply(on, lights) == "Yes, the Christmas lights are on."
    assert status_reply(off, lights) == "No, the Christmas lights are off."
    unknown = status_reply({a: "unavailable"}, lights)
    assert unknown == "I can't tell whether the Christmas lights are on right now."
    only = status_reply({a: "on", b: "on", c: "off"}, lights)
    assert only == f"Only {intent.name_of(b)} and {intent.name_of(a)} are on.", only


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
