"""Test fixtures: a fake panel instead of Bluetooth."""

import asyncio
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ble_pixel_stream.const import DOMAIN

ADDR = "AA:BB:CC:DD:EE:01"
ADDR2 = "AA:BB:CC:DD:EE:02"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


class FakeClient:
    """Records writes and ACKs each one like the panel's FA03 notification."""

    def __init__(self, panel):
        self.panel = panel
        self.is_connected = True
        self._handler = None
        self._disconnected_callback = None

    async def start_notify(self, uuid, handler):
        self._handler = handler

    async def write_gatt_char(self, uuid, data, response=False):
        if not self.is_connected:
            from bleak import BleakError
            raise BleakError("disconnected")
        self.panel.writes.append(bytes(data))
        if self.panel.write_delay:
            await asyncio.sleep(self.panel.write_delay)
        if self.panel.ack and self._handler:
            asyncio.get_running_loop().call_soon(self._handler, None, b"\x05\x00\x00\x00\x01")

    async def disconnect(self):
        self.is_connected = False
        self.panel.disconnects += 1


class FakePanel:
    def __init__(self):
        self.writes: list[bytes] = []
        self.connects = 0
        self.disconnects = 0
        self.ack = True
        self.write_delay = 0.0
        self.clients: list[FakeClient] = []

    async def connect(self, device, disconnected_callback, name=DOMAIN):
        self.connects += 1
        client = FakeClient(self)
        client._disconnected_callback = disconnected_callback
        self.clients.append(client)
        return client

    def commands(self):
        """Simple commands written, as (cmd, data) tuples (frame data excluded)."""
        out = []
        for w in self.writes:
            if len(w) >= 4 and int.from_bytes(w[:2], "little") == len(w) and w[2:4] != b"\x02\x00":
                out.append((int.from_bytes(w[2:4], "little"), w[4:]))
        return out

    def frames(self):
        return [w for w in self.writes if w[2:4] == b"\x02\x00"]


@pytest.fixture
def panel():
    fake = FakePanel()
    with patch("custom_components.ble_pixel_stream.connection.connect_client", fake.connect), \
         patch("custom_components.ble_pixel_stream.connection.ble_device", lambda hass, a: object()):
        yield fake


@pytest.fixture
def frames_dir(hass, tmp_path):
    """Four tiny 'PNG' frames; the fake panel does not decode them."""
    d = tmp_path / "frames"
    d.mkdir()
    for i in range(4):
        (d / f"frame_{i:04d}.png").write_bytes(b"\x89PNG" + bytes([i]) * 40)
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    return d


async def setup_panel(hass, address=ADDR, **options):
    hass.config.components.add("bluetooth")  # skip the real Bluetooth stack
    entry = MockConfigEntry(domain=DOMAIN, unique_id=address, title=f"Panel {address[-2:]}",
                            data={"address": address, "name": "Panel"}, options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
