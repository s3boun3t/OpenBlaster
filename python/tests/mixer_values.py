# SPDX-License-Identifier: GPL-2.0-only
"""Value double for application tests. Native ownership stays in the ABI suite."""
from dataclasses import replace
import errno

from sbae9kit import mixer


class MixerValues:
    def __init__(self, controls, values):
        self.controls = controls
        self.values = values

    def resolve(self, key):
        inventory = list(self.controls.values())
        indexed = {c.numid: c for c in inventory}
        if len(indexed) != len(inventory) or any(n <= 0 for n in indexed):
            raise mixer.AlsaError(errno.ESTALE, "Invalid inventory")
        c = mixer.resolve(mixer.by_name(inventory), indexed, key)
        if not c.readable:
            raise mixer.AlsaError(errno.EACCES, "Unreadable control")
        if not 1 <= c.count <= 128:
            raise mixer.AlsaError(errno.EINVAL, "Invalid channel count")
        return c

    def value_key(self, c):
        if c.identity in self.values or sum(item.name == c.name for item in self.controls.values()) > 1:
            return c.identity
        return c.name

    def get(self, key, *, channels=False):
        c = self.resolve(key)
        slot = self.value_key(c)
        if slot not in self.values:
            raise mixer.AlsaError(errno.EIO, "Missing readback")
        value = self.values[slot]
        values = value if type(value) is tuple else (value,)
        if len(values) != c.count:
            raise mixer.AlsaError(errno.EINVAL, "Incomplete readback")
        if channels:
            return tuple(mixer.read_channel(c, v) for v in values)
        return mixer.read_channel(c, values[0])

    def set(self, key, value, *, write):
        c = self.resolve(key)
        if c.inactive or not c.writable:
            raise mixer.AlsaError(errno.EACCES, "Unavailable control")
        if not callable(write):
            raise ValueError("Expected synchronous writer")
        before = replace(c, items=c.items.copy())
        values = mixer.channel_values(c, value)
        self.get(c, channels=True)
        if self.resolve(c) != before:
            raise mixer.AlsaError(errno.ESTALE, "Changed control")
        result = write(None, None)
        if result < 0:
            raise mixer._error(result, "Simulated write failed")
        self.values[self.value_key(c)] = values if c.count > 1 else mixer.read_channel(c, values[0])
