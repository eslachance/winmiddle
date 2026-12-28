"""Track Ctrl/Alt/Shift/Super from keyboards (no exclusive grab)."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field

from evdev import InputDevice, ecodes, list_devices

from winmiddle.devices import NodeIdentity, nodeIdentity

log = logging.getLogger("winmiddle.modifiers")

_MODIFIER_CODES = (
    ecodes.KEY_LEFTCTRL,
    ecodes.KEY_RIGHTCTRL,
    ecodes.KEY_LEFTALT,
    ecodes.KEY_RIGHTALT,
    ecodes.KEY_LEFTSHIFT,
    ecodes.KEY_RIGHTSHIFT,
    ecodes.KEY_LEFTMETA,
    ecodes.KEY_RIGHTMETA,
)

MODIFIER_ALIASES = {
    "none": (),
    "ctrl": (ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL),
    "control": (ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL),
    "alt": (ecodes.KEY_LEFTALT, ecodes.KEY_RIGHTALT),
    "shift": (ecodes.KEY_LEFTSHIFT, ecodes.KEY_RIGHTSHIFT),
    "super": (ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA),
    "meta": (ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA),
    "win": (ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA),
    "mod4": (ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA),
}


def normalizeModifierName(name: str) -> str:
    key = (name or "none").strip().lower()
    if key not in MODIFIER_ALIASES:
        raise ValueError(
            f"Unknown modifier {name!r}; use none, ctrl, alt, shift, or super"
        )
    if key == "control":
        return "ctrl"
    if key in {"meta", "win", "mod4"}:
        return "super"
    return key


@dataclass
class ModifierTracker:
    """Watch keyboard EV_KEY for modifier down/up without grabbing devices."""

    devices: list[InputDevice] = field(default_factory=list)
    _down: set[int] = field(default_factory=set)
    # Nodes already found not to be keyboards. Reopening them on every rescan
    # stalls the input thread (closing an otherwise unused node is slow).
    _ignored: dict[str, NodeIdentity] = field(default_factory=dict)

    @classmethod
    def open(cls) -> ModifierTracker:
        tracker = cls()
        tracker.rescan()
        log.info("modifier tracker watching %d keyboard device(s)", len(tracker.devices))
        return tracker

    def rescan(self) -> None:
        """Open keyboards we are not watching yet (hotplug / mode switch)."""
        known = {device.path for device in self.devices}
        paths = list_devices()
        for path in self._ignored.keys() - set(paths):
            del self._ignored[path]
        for path in paths:
            if path in known:
                continue
            identity = nodeIdentity(path)
            if identity is None or self._ignored.get(path) == identity:
                continue
            try:
                device = InputDevice(path)
            except OSError:
                continue
            try:
                keys = device.capabilities().get(ecodes.EV_KEY, [])
            except OSError:
                device.close()
                continue
            # Keyboards have KEY_A; also accept devices that only expose modifiers.
            if ecodes.KEY_A not in keys and ecodes.KEY_LEFTCTRL not in keys:
                device.close()
                self._ignored[path] = identity
                continue
            if not os.access(path, os.R_OK):
                device.close()
                continue
            try:
                for code in device.active_keys():
                    if code in _MODIFIER_CODES:
                        self._down.add(code)
                self.devices.append(device)
            except OSError:
                device.close()

    @property
    def fds(self) -> list[int]:
        return [device.fd for device in self.devices]

    def deviceForFd(self, fd: int) -> InputDevice | None:
        for device in self.devices:
            if device.fd == fd:
                return device
        return None

    def handleEvent(self, event) -> None:
        if event.type != ecodes.EV_KEY:
            return
        # value: 0=up 1=down 2=repeat
        if event.value == 0:
            self._down.discard(event.code)
        elif event.value == 1:
            self._down.add(event.code)

    def drain(self, device: InputDevice) -> None:
        try:
            for event in device.read():
                self.handleEvent(event)
        except BlockingIOError:
            return
        except OSError:
            # Device vanished: its fd stays "readable" forever and would
            # spin the input loop at 100% CPU, so stop watching it.
            self.dropDevice(device)

    def dropDevice(self, device: InputDevice) -> None:
        if device in self.devices:
            self.devices.remove(device)
        try:
            device.close()
        except Exception:
            pass
        # Keys held on a vanished keyboard will never send their release.
        self._down.clear()

    def isModifierHeld(self, modifierName: str) -> bool:
        name = normalizeModifierName(modifierName)
        codes = MODIFIER_ALIASES[name]
        if not codes:
            return True  # "none" → always satisfied
        return any(code in self._down for code in codes)

    def close(self) -> None:
        for device in self.devices:
            try:
                device.close()
            except Exception:
                pass
        self.devices.clear()
