"""Device-loss, multi-pointer bank, and reconnect helpers."""

from __future__ import annotations

import threading
from unittest.mock import MagicMock, patch

from evdev import ecodes

from winmiddle.devices import (
    DeviceLostError,
    PointerBank,
    PointerDevice,
    PointerInfo,
    closePointerDevice,
    filterPointerInfos,
    iterDeviceEventsWithExtras,
    probePointerInfos,
    waitForPointerDevice,
)


def testDeviceLostErrorOnReadFailure() -> None:
    device = MagicMock()
    device.fd = 3
    device.read.side_effect = OSError(19, "No such device")

    with patch("winmiddle.devices.select.select", return_value=([3], [], [])):
        gen = iterDeviceEventsWithExtras(device, [], timeoutSec=0.01)
        raised = False
        try:
            next(gen)
        except DeviceLostError:
            raised = True
        assert raised


def testDeviceLostErrorOnSelectFailure() -> None:
    device = MagicMock()
    device.fd = 3

    with patch(
        "winmiddle.devices.select.select",
        side_effect=OSError(9, "Bad file descriptor"),
    ):
        gen = iterDeviceEventsWithExtras(device, [], timeoutSec=0.01)
        raised = False
        try:
            next(gen)
        except DeviceLostError:
            raised = True
        assert raised


def testWaitForPointerDeviceStops() -> None:
    stop = threading.Event()
    stop.set()
    assert waitForPointerDevice(stopEvent=stop, pollSec=0.01) is None


def testWaitForPointerDeviceReturnsWhenAvailable() -> None:
    stop = threading.Event()
    fake = PointerDevice(
        path="/dev/input/event99",
        name="Fake",
        vendor=0x1234,
        product=0x5678,
        device=MagicMock(),
    )
    with patch("winmiddle.devices.pickPointerDevice", return_value=fake):
        got = waitForPointerDevice(stopEvent=stop, pollSec=0.01)
    assert got is fake


def testClosePointerDeviceBestEffort() -> None:
    device = MagicMock()
    device.ungrab.side_effect = OSError("already gone")
    pointer = PointerDevice(
        path="/dev/input/event0",
        name="Gone",
        vendor=1,
        product=2,
        device=device,
    )
    closePointerDevice(pointer)
    assert pointer.device is None
    device.close.assert_called_once()


def testFilterPointerInfosKeepsAllWithoutPreference() -> None:
    infos = [
        PointerInfo("/dev/input/event1", "A", 1, 1),
        PointerInfo("/dev/input/event2", "B", 2, 2),
    ]
    assert filterPointerInfos(infos) == infos


def testFilterPointerInfosIncludesSameNameSiblings() -> None:
    infos = [
        PointerInfo("/dev/input/event10", "Keychron Mouse", 0x3434, 0x0B10),
        PointerInfo("/dev/input/event20", "Keychron Mouse", 0x3434, 0x0B11),
        PointerInfo("/dev/input/event30", "Other", 0x1111, 0x2222),
    ]
    selected = filterPointerInfos(
        infos,
        preferredPath="/dev/input/event10",
        vendor=0x3434,
        product=0x0B10,
    )
    paths = {item.path for item in selected}
    assert paths == {"/dev/input/event10", "/dev/input/event20"}


def testFilterPointerInfosUsesRememberedNames() -> None:
    infos = [
        PointerInfo("/dev/input/event20", "Keychron Mouse", 0x3434, 0x0B11),
    ]
    selected = filterPointerInfos(
        infos,
        preferredPath="/dev/input/event10",
        vendor=0x3434,
        product=0x0B10,
        preferredNames={"Keychron Mouse"},
    )
    assert [item.path for item in selected] == ["/dev/input/event20"]


def testPointerBankDropsLostAndAddsNew() -> None:
    bank = PointerBank(grab=False, rescanSec=0.01)
    first = PointerDevice(
        path="/dev/input/event1",
        name="Dongle",
        vendor=1,
        product=1,
        device=MagicMock(fd=11),
    )
    bank.byPath[first.path] = first

    probed = [
        PointerInfo("/dev/input/event1", "Dongle", 1, 1),
        PointerInfo("/dev/input/event2", "BT", 1, 2),
    ]
    opened = PointerDevice(
        path="/dev/input/event2",
        name="BT",
        vendor=1,
        product=2,
        device=MagicMock(fd=12),
    )

    with (
        patch("winmiddle.devices.probePointerInfos", return_value=probed),
        patch("winmiddle.devices.openPointerDevice", return_value=opened),
    ):
        added, removed = bank.sync()

    assert removed == []
    assert [item.path for item in added] == ["/dev/input/event2"]
    assert set(bank.byPath) == {"/dev/input/event1", "/dev/input/event2"}

    probedGone = [PointerInfo("/dev/input/event2", "BT", 1, 2)]
    with (
        patch("winmiddle.devices.probePointerInfos", return_value=probedGone),
        patch("winmiddle.devices.openPointerDevice") as openMock,
    ):
        added, removed = bank.sync()
    openMock.assert_not_called()
    assert removed == ["/dev/input/event1"]
    assert set(bank.byPath) == {"/dev/input/event2"}


def _fakeInputDevice(path: str, *, mouse: bool) -> MagicMock:
    caps = (
        {
            ecodes.EV_KEY: [ecodes.BTN_MIDDLE],
            ecodes.EV_REL: [ecodes.REL_X, ecodes.REL_Y],
        }
        if mouse
        else {ecodes.EV_KEY: [ecodes.KEY_POWER]}
    )
    device = MagicMock()
    device.name = f"fake {path}"
    device.capabilities.return_value = caps
    return device


def testProbeOpensOnlyNewNodes() -> None:
    cache: dict = {}
    nodes = {"event1": (1, 1, 1), "event2": (2, 2, 2)}
    mice = {"event1"}
    opened: list[str] = []

    def openFake(path: str) -> MagicMock:
        opened.append(path)
        return _fakeInputDevice(path, mouse=path in mice)

    def scan() -> list[str]:
        opened.clear()
        return [info.path for info in probePointerInfos(cache)]

    with (
        patch("winmiddle.devices.list_devices", side_effect=lambda: list(nodes)),
        patch("winmiddle.devices.nodeIdentity", side_effect=nodes.get),
        patch("winmiddle.devices.InputDevice", side_effect=openFake),
    ):
        assert scan() == ["event1"]
        assert opened == ["event1", "event2"]

        # Unchanged: nothing is opened, the mouse is still reported.
        assert scan() == ["event1"]
        assert opened == []

        # Hotplug: only the new node is opened.
        nodes["event3"] = (3, 3, 3)
        mice.add("event3")
        assert scan() == ["event1", "event3"]
        assert opened == ["event3"]

        # Same path, different device: probed again.
        nodes["event2"] = (4, 2, 9)
        mice.add("event2")
        assert scan() == ["event1", "event2", "event3"]
        assert opened == ["event2"]

        # Unplugged: no longer reported or remembered.
        del nodes["event1"]
        assert scan() == ["event2", "event3"]
        assert opened == []
        assert "event1" not in cache


def testProbeRetriesNodeThatFailedToOpen() -> None:
    cache: dict = {}
    good = _fakeInputDevice("event1", mouse=True)
    with (
        patch("winmiddle.devices.list_devices", return_value=["event1"]),
        patch("winmiddle.devices.nodeIdentity", return_value=(1, 1, 1)),
        patch("winmiddle.devices.InputDevice", side_effect=[OSError(13, "denied"), good]),
    ):
        assert probePointerInfos(cache) == []
        assert [info.path for info in probePointerInfos(cache)] == ["event1"]
