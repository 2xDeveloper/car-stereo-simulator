"""Feeds saved btmon text to the fake car's radio reader. Runs on any PC: BlueZ and GLib are replaced by empty stand-ins."""
import os
import sys
import types
import unittest

for name in ("dbus", "dbus.mainloop", "dbus.mainloop.glib", "dbus.service", "gi", "gi.repository"):
    sys.modules.setdefault(name, types.ModuleType(name))
sys.modules["dbus"].service = sys.modules["dbus.service"]
sys.modules["dbus"].mainloop = sys.modules["dbus.mainloop"]
sys.modules["dbus.mainloop"].glib = sys.modules["dbus.mainloop.glib"]
sys.modules["dbus.service"].Object = object
sys.modules["dbus.service"].method = lambda *a, **k: (lambda f: f)
sys.modules["gi.repository"].GLib = types.SimpleNamespace()

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "vm"))
import fakecar  # noqa: E402

CALL_OPENS = """\
> HCI Event: Connection Request (0x04) plen 10                     #101 [hci0] 12.100
        Address: 00:00:00:00:00:01
        Link type: eSCO (0x02)
> HCI Event: Synchronous Connect Complete (0x2c) plen 17           #104 [hci0] 12.180
        Status: Success (0x00)
        Handle: 7
""".splitlines()

CALL_CLOSES = """\
> HCI Event: Disconnect Complete (0x05) plen 4                     #190 [hci0] 15.900
        Status: Success (0x00)
        Handle: 7
        Reason: Remote User Terminated Connection (0x13)
""".splitlines()

OTHER_LINK_CLOSES = [line.replace("Handle: 7", "Handle: 11") for line in CALL_CLOSES]

CALL_FAILS = """\
> HCI Event: Synchronous Connect Complete (0x2c) plen 17           #104 [hci0] 12.180
        Status: Connection Rejected due to Limited Resources (0x0d)
""".splitlines()


class RadioReader(unittest.TestCase):
    def setUp(self):
        fakecar.log.clear()
        fakecar.state.update(call_link="closed", sco_handles=set(), player="playing", paused_by_us=False)
        fakecar.state["knobs"]["pause_on_call"] = 1
        self.pressed = []
        fakecar.player = self.pressed.append

    def events(self):
        return [e["ev"] for e in fakecar.log]

    def test_call_link_opens_and_closes(self):
        fakecar.read_btmon(CALL_OPENS)
        self.assertEqual(fakecar.state["call_link"], "open")
        self.assertIn("call link REQUESTED by the phone (eSCO)", self.events())
        fakecar.read_btmon(CALL_CLOSES)
        self.assertEqual(fakecar.state["call_link"], "closed")
        self.assertEqual(fakecar.state["sco_handles"], set())

    def test_car_pauses_the_music_for_a_call_and_brings_it_back(self):
        fakecar.read_btmon(CALL_OPENS)
        self.assertEqual(self.pressed, ["Pause"])
        fakecar.read_btmon(CALL_CLOSES)
        self.assertEqual(self.pressed, ["Pause", "Play"])

    def test_a_car_without_that_habit_leaves_the_music_alone(self):
        fakecar.state["knobs"]["pause_on_call"] = 0
        fakecar.read_btmon(CALL_OPENS + CALL_CLOSES)
        self.assertEqual(self.pressed, [])

    def test_music_that_was_already_paused_stays_paused(self):
        fakecar.state["player"] = "paused"
        fakecar.read_btmon(CALL_OPENS + CALL_CLOSES)
        self.assertEqual(self.pressed, [])

    def test_another_link_closing_is_not_the_call(self):
        fakecar.read_btmon(CALL_OPENS + OTHER_LINK_CLOSES)
        self.assertEqual(fakecar.state["call_link"], "open")

    def test_failed_call_link_is_reported(self):
        fakecar.read_btmon(CALL_FAILS)
        self.assertEqual(fakecar.state["call_link"], "closed")
        self.assertTrue(any(e.startswith("call link FAILED") for e in self.events()))

    def test_stream_and_hands_free_lines(self):
        fakecar.read_btmon(["      AVDTP: Suspend (0x09) Command (0x00) type 0x00 label 3 nosp 0", "      AT+BRSF=144"])
        self.assertEqual(self.events(), ["music stream suspend", "hands-free AT+BRSF=144"])


if __name__ == "__main__":
    unittest.main()
