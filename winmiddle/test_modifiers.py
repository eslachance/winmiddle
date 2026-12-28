"""ModifierTracker must drop vanished keyboards instead of spinning select()."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from evdev import ecodes

from winmiddle.modifiers import ModifierTracker


class _DeadDevice:
    path = "/dev/input/event4"
    fd = 99

    def read(self):
        raise OSError(19, "No such device")

    def close(self):
        pass


def testDrainDropsDeadDevice():
    dead = _DeadDevice()
    tracker = ModifierTracker(devices=[dead])
    tracker._down.add(1)
    tracker.drain(dead)
    assert tracker.devices == []
    assert tracker.fds == []
    assert not tracker._down


def testRescanOpensNonKeyboardsOnlyOnce():
    nodes = {"event1": (1, 1, 1)}
    keyboards = set()
    opened = []

    def openFake(path):
        device = MagicMock(path=path)
        key = ecodes.KEY_A if path in keyboards else ecodes.KEY_POWER
        device.capabilities.return_value = {ecodes.EV_KEY: [key]}
        device.active_keys.return_value = []
        opened.append(device)
        return device

    tracker = ModifierTracker()
    with (
        patch("winmiddle.modifiers.list_devices", side_effect=lambda: list(nodes)),
        patch("winmiddle.modifiers.nodeIdentity", side_effect=nodes.get),
        patch("winmiddle.modifiers.InputDevice", side_effect=openFake),
        patch("winmiddle.modifiers.os.access", return_value=True),
    ):
        tracker.rescan()
        tracker.rescan()
        assert len(opened) == 1
        opened[0].close.assert_called_once()
        assert tracker.devices == []

        # Event number reused by a keyboard: picked up.
        nodes["event1"] = (2, 1, 5)
        keyboards.add("event1")
        tracker.rescan()
        assert [device.path for device in tracker.devices] == ["event1"]


if __name__ == "__main__":
    testDrainDropsDeadDevice()
    testRescanOpensNonKeyboardsOnlyOnce()
    print("ok")
