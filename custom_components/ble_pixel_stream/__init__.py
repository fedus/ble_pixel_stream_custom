"""BLE Pixel Stream: stream PNG frames live to an iPixel Color LED panel.

Bypasses the panel's GIF decoder entirely (it stutters on long GIFs and can
bootloop): every frame is sent as a DIY-mode PNG, paced by Home Assistant.

Connection model: with "Keep connection alive" (default) the integration
holds the panel's single BLE connection and a watchdog heals drops; the
display stays dark while idle and ``play`` switches it on and off again.
With an idle timeout the connection is opened on demand and dropped after
that many quiet seconds, which frees the panel for the phone app or another
integration between plays. Without keep-alive each call connects, does its
work and disconnects.

Services (all take an optional ``address``; required with several panels):

  ble_pixel_stream.play          frames_dir, fps, repeat, if_busy
  ble_pixel_stream.stop          stop the running play
  ble_pixel_stream.power         power: true/false
  ble_pixel_stream.default_mode  leave DIY drawing, back to the panel default
  ble_pixel_stream.connect       connect now (and keep alive)
  ble_pixel_stream.disconnect    stop playing, drop the connection, stop keep-alive

Per panel, ``binary_sensor.*_connected`` and ``binary_sensor.*_playing``
report the link and whether a clip is streaming.
"""

import asyncio
import contextlib
import json
import logging
import os
from dataclasses import dataclass, field

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .connection import LINK_ERRORS, PanelConnection
from .const import (
    CLIP_META,
    DEFAULT_FPS,
    DEFAULT_OPTIONS,
    DOMAIN,
    IF_BUSY_QUEUE,
    IF_BUSY_REPLACE,
    IF_BUSY_SKIP,
    MAX_FPS,
    MIN_FPS,
    OPT_IDLE_TIMEOUT,
    OPT_KEEP_CONNECTION,
    OPT_POWER_OFF_AFTER_PLAY,
)
from .helpers import normalize_address, to_bool
from .protocol import CMD_DEFAULT_MODE, CMD_POWER

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BINARY_SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def _address(value) -> str:
    if value in (None, ""):
        return ""
    address = normalize_address(value)
    if address is None:
        raise vol.Invalid(f"not a Bluetooth address: {value!r}")
    return address


ADDRESS = {vol.Optional("address", default=""): _address}
PLAY_SCHEMA = vol.Schema(
    {
        vol.Required("frames_dir"): vol.All(cv.string, vol.Strip, vol.Length(min=1)),
        # Coerce: templates in service data render to strings ("4.0")
        vol.Optional("fps"): vol.All(vol.Coerce(float), vol.Range(min=MIN_FPS, max=MAX_FPS)),
        vol.Optional("repeat", default=1): vol.All(vol.Coerce(int), vol.Range(min=1, max=10)),
        vol.Optional("if_busy", default=IF_BUSY_SKIP): vol.In(
            [IF_BUSY_SKIP, IF_BUSY_REPLACE, IF_BUSY_QUEUE]),
        **ADDRESS,
    }
)
POWER_SCHEMA = vol.Schema({vol.Required("power"): to_bool, **ADDRESS})
ADDRESS_SCHEMA = vol.Schema(ADDRESS)


# ---------------------------------------------------------------- helpers
def entry_options(entry: ConfigEntry) -> dict:
    """Options (Configure...) with defaults for older entries."""
    opts = {**DEFAULT_OPTIONS, **(entry.options or {})}
    return {
        OPT_KEEP_CONNECTION: to_bool(opts[OPT_KEEP_CONNECTION]),
        OPT_POWER_OFF_AFTER_PLAY: to_bool(opts[OPT_POWER_OFF_AFTER_PLAY]),
        OPT_IDLE_TIMEOUT: max(0, int(float(opts[OPT_IDLE_TIMEOUT] or 0))),
    }


def _entry_for(hass: HomeAssistant, address: str) -> ConfigEntry | None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.data.get("address", "").upper() == address:
            return entry
    return None


def _target_address(hass: HomeAssistant, call: ServiceCall) -> str:
    address = call.data.get("address") or ""
    if address:
        return address
    entries = hass.config_entries.async_entries(DOMAIN)
    if not entries:
        raise HomeAssistantError(
            "No BLE Pixel Stream panel configured. Add the integration "
            "(Settings > Devices & Services > Add Integration) or pass an "
            "'address' in the service call."
        )
    if len(entries) > 1:
        raise HomeAssistantError("Several panels configured; pass the 'address' of the target panel.")
    return entries[0].data["address"].upper()


def _manager(hass: HomeAssistant, address: str) -> PanelConnection | None:
    """The persistent connection of a configured panel with keep-alive on."""
    return hass.data.get(DOMAIN, {}).get("connections", {}).get(address)


@dataclass
class _PanelCalls:
    """Serializes service calls per panel, so a play and e.g. a power call
    never fight over the panel's single connection."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    conn: PanelConnection | None = None  # the connection a play is streaming on


def _calls(hass: HomeAssistant, address: str) -> _PanelCalls:
    return hass.data.setdefault(DOMAIN, {}).setdefault("calls", {}).setdefault(
        address, _PanelCalls())


def _stop_play(hass: HomeAssistant, address: str, skip_power_off: bool = False) -> bool:
    conn = _calls(hass, address).conn
    return conn.cancel_play(skip_power_off) if conn is not None else False


@contextlib.asynccontextmanager
async def _panel(hass: HomeAssistant, address: str):
    """A connected PanelConnection for one service call.

    Uses the persistent connection when there is one (and keeps it alive
    afterwards); otherwise opens a temporary one and closes it again.
    BLE failures become HomeAssistantError.
    """
    mgr = _manager(hass, address)
    try:
        if mgr is not None:
            async with mgr.session():
                yield mgr
            mgr.start_watchdog()
            return
        entry = _entry_for(hass, address)
        power_off = entry_options(entry)[OPT_POWER_OFF_AFTER_PLAY] if entry else True
        conn = PanelConnection(hass, address, power_off_after_play=power_off, persistent=False)
        async with conn.lock:
            try:
                await conn.connect()
                yield conn
            finally:
                await conn._drop(quiet=True)
    except LINK_ERRORS as err:
        if mgr is not None:
            await mgr.invalidate()
        raise HomeAssistantError(f"Bluetooth error talking to panel {address}: {err}") from err


def _load_clip(hass: HomeAssistant, frames_dir: str):
    """Read frame_*.png (sorted) and the optional clip.json fps. Blocking I/O."""
    if not hass.config.is_allowed_path(frames_dir):
        raise HomeAssistantError(
            f"frames_dir {frames_dir} is not in an allowed directory. Use a folder "
            "under /config/www or add it to allowlist_external_dirs."
        )
    if not os.path.isdir(frames_dir):
        raise HomeAssistantError(f"frames_dir not found: {frames_dir}")
    names = sorted(f for f in os.listdir(frames_dir) if f.startswith("frame_") and f.endswith(".png"))
    if not names:
        raise HomeAssistantError(f"no frame_*.png files in {frames_dir}")
    try:
        frames = []
        for name in names:
            with open(os.path.join(frames_dir, name), "rb") as fh:
                frames.append(fh.read())
    except OSError as err:
        raise HomeAssistantError(f"cannot read frames from {frames_dir}: {err}") from err
    fps = None
    meta_path = os.path.join(frames_dir, CLIP_META)
    if os.path.isfile(meta_path):
        try:
            with open(meta_path, encoding="utf-8") as fh:
                fps = float(json.load(fh)["fps"])
        except (OSError, ValueError, KeyError, TypeError) as err:
            _LOGGER.warning("ignoring unreadable %s: %s", meta_path, err)
    return frames, fps


# ---------------------------------------------------------------- services
async def _play(call: ServiceCall) -> None:
    hass = call.hass
    address = _target_address(hass, call)
    # validate before touching Bluetooth; file I/O off the event loop
    frames, clip_fps = await hass.async_add_executor_job(_load_clip, hass, call.data["frames_dir"])
    fps = call.data.get("fps") or clip_fps or DEFAULT_FPS
    if not MIN_FPS <= fps <= MAX_FPS:
        _LOGGER.warning("clip fps %.2f is out of range; using %.2f..%.2f", fps, MIN_FPS, MAX_FPS)
        fps = min(MAX_FPS, max(MIN_FPS, fps))
    repeat = call.data["repeat"]
    if_busy = call.data["if_busy"]

    calls = _calls(hass, address)
    if calls.lock.locked():
        if if_busy == IF_BUSY_SKIP:
            _LOGGER.warning("panel %s is busy (a play is running); skipping this play. "
                            "Use if_busy: replace or queue to change that.", address)
            return
        if if_busy == IF_BUSY_REPLACE:
            _stop_play(hass, address, skip_power_off=True)
    async with calls.lock:
        async with _panel(hass, address) as conn:
            calls.conn = conn
            try:
                finished = await conn.play(frames, fps, repeat)
            finally:
                calls.conn = None
    if finished:
        _LOGGER.info("streamed %d frames x%d at %.1f fps to %s", len(frames), repeat, fps, address)
    else:
        _LOGGER.info("play on %s was stopped", address)


async def _simple(call: ServiceCall, cmd: int, data: bytes = b"") -> None:
    """A power/mode command. It interrupts a running play rather than wait for it."""
    hass = call.hass
    address = _target_address(hass, call)
    calls = _calls(hass, address)
    _stop_play(hass, address, skip_power_off=True)
    async with calls.lock:
        async with _panel(hass, address) as conn:
            await conn.simple_command(cmd, data)


async def _power(call: ServiceCall) -> None:
    await _simple(call, CMD_POWER, b"\x01" if call.data["power"] else b"\x00")


async def _default_mode(call: ServiceCall) -> None:
    await _simple(call, CMD_DEFAULT_MODE)


async def _stop(call: ServiceCall) -> None:
    address = _target_address(call.hass, call)
    if not _stop_play(call.hass, address):
        _LOGGER.debug("stop: nothing is playing on %s", address)


async def _connect(call: ServiceCall) -> None:
    address = _target_address(call.hass, call)
    if _manager(call.hass, address) is None:
        raise HomeAssistantError(
            "Keep-alive is disabled for this panel. Enable 'Keep connection "
            "alive' in Configure, or use the play/power services instead."
        )
    async with _panel(call.hass, address):
        pass


async def _disconnect(call: ServiceCall) -> None:
    address = _target_address(call.hass, call)
    mgr = _manager(call.hass, address)
    if mgr is None:
        raise HomeAssistantError("No persistent connection for this panel (keep-alive is disabled).")
    await mgr.disconnect(stop_keep_alive=True)


SERVICES = (
    ("play", _play, PLAY_SCHEMA),
    ("stop", _stop, ADDRESS_SCHEMA),
    ("power", _power, POWER_SCHEMA),
    ("default_mode", _default_mode, ADDRESS_SCHEMA),
    ("connect", _connect, ADDRESS_SCHEMA),
    ("disconnect", _disconnect, ADDRESS_SCHEMA),
)


# ---------------------------------------------------------------- setup
async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the services once, so automations referencing them validate
    even while no panel is loaded."""
    for name, handler, schema in SERVICES:
        hass.services.async_register(DOMAIN, name, handler, schema=schema)
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    opts = entry_options(entry)
    address = entry.data["address"].upper()
    conns = hass.data.setdefault(DOMAIN, {}).setdefault("connections", {})
    old = conns.pop(address, None)
    if old is not None:
        await old.disconnect(stop_keep_alive=True)
    if opts[OPT_KEEP_CONNECTION]:
        mgr = PanelConnection(
            hass, address,
            power_off_after_play=opts[OPT_POWER_OFF_AFTER_PLAY],
            idle_timeout=opts[OPT_IDLE_TIMEOUT],
        )
        conns[address] = mgr
        if not mgr.idle_timeout:
            # connect right away (and heal drops); setup succeeds even if
            # the panel is asleep. With an idle timeout, connect on demand.
            mgr.start_watchdog()
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    address = entry.data["address"].upper()
    _stop_play(hass, address)
    mgr = hass.data.get(DOMAIN, {}).get("connections", {}).pop(address, None)
    if mgr is not None:
        await mgr.disconnect(stop_keep_alive=True)
    return True
