"""BLE connection to one panel: connect, write, stream, keep-alive watchdog."""

import asyncio
import contextlib
import inspect
import logging

from bleak import BleakClient, BleakError
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import DOMAIN, signal_status
from .protocol import (
    ACK_TIMEOUT,
    ACK_TIMEOUT_SIMPLE,
    CHUNK_SIZE,
    CMD_DIY_MODE,
    CMD_POWER,
    NOTIFY_UUID,
    WRITE_UUID,
    AckManager,
    build_data_windows,
    build_simple_command,
)

_LOGGER = logging.getLogger(__name__)

CONN_CHECK_INTERVAL = 15.0
BACKOFF_START = 5.0
BACKOFF_MAX = 60.0
SETTLE_AFTER_MODE = 0.25
# After a frame's ACK times out, give a late ACK this long to arrive and be
# discarded, so it is not taken for the NEXT frame's ACK (which would send a
# frame while the panel is still busy and keep the pacing off by one).
LATE_ACK_GRACE = 0.2
POWER_OFF_TIMEOUT = 3.0

# Errors that mean "the BLE link failed"; anything else is a bug.
LINK_ERRORS = (BleakError, asyncio.TimeoutError, OSError)


def status(hass: HomeAssistant, address: str) -> dict:
    """Mutable connected/playing state of a panel, read by the binary sensors."""
    store = hass.data.setdefault(DOMAIN, {}).setdefault("status", {})
    return store.setdefault(address, {"connected": False, "playing": False})


def set_status(hass: HomeAssistant, address: str, **changes) -> None:
    state = status(hass, address)
    for key, value in changes.items():
        if state.get(key) != value:
            state[key] = value
            # the value travels with the signal: entities update later (on
            # the next loop turn), when a short play may already be over
            async_dispatcher_send(hass, signal_status(address), key, value)


def ble_device(hass: HomeAssistant, address: str):
    device = bluetooth.async_ble_device_from_address(hass, address, connectable=True)
    if device is None:
        raise HomeAssistantError(
            f"Panel {address} is not visible to Home Assistant Bluetooth. "
            "Power-cycle the panel and check your Bluetooth adapter or proxy."
        )
    return device


def _client_connected(client) -> bool:
    """True if the bleak client has a live link (property on new bleak, method on old)."""
    if client is None:
        return False
    try:
        raw = client.is_connected
        if callable(raw):
            raw = raw()
    except Exception:  # noqa: BLE001 - never blow up a service call here
        return False
    return bool(raw)


_RETRY_CONNECTOR = None  # None = unresolved yet; False = unavailable; tuple = ready


def _retry_connector():
    """Resolve HA's bleak-retry-connector once.

    HA patches ``bleak.BleakClient`` with habluetooth's ``BleakClientWrapper``,
    which logs "called without bleak-retry-connector" unless the client was
    made by ``establish_connection()`` (which also retries and caches GATT
    services). Use it whenever it is importable; else connect directly.
    """
    global _RETRY_CONNECTOR
    if _RETRY_CONNECTOR is None:
        try:
            from bleak_retry_connector import establish_connection
            from habluetooth.wrappers import BleakClientWrapper
        except ImportError:
            _RETRY_CONNECTOR = False
        else:
            # bleak-retry-connector v4+ requires "name"; older ones lack it
            params = inspect.signature(establish_connection).parameters
            _RETRY_CONNECTOR = (BleakClientWrapper, establish_connection, "name" in params)
    return _RETRY_CONNECTOR


async def connect_client(device, disconnected_callback, name=DOMAIN):
    """Return a CONNECTED client; the caller owns the disconnect."""
    retry = _retry_connector()
    if retry:
        wrapper, establish, has_name = retry
        if has_name:
            return await establish(wrapper, device, name,
                                   disconnected_callback=disconnected_callback)
        return await establish(wrapper, device, disconnected_callback=disconnected_callback)
    client = BleakClient(device, timeout=15.0, disconnected_callback=disconnected_callback)
    await client.connect()
    return client


async def write_command(client, payload: bytes, ack: AckManager, timeout: float,
                        warn: bool = False) -> bool:
    """Write one command in <=244-byte chunks, then wait for the panel's ACK.

    Simple commands are not reliably ACKed, so a missing ACK is tolerated
    (debug log). For frame data (``warn=True``) it is a WARNING, because it
    costs ``timeout`` seconds of visible freeze. Returns True if ACKed.
    """
    if client is None:
        raise BleakError("not connected")
    ack.reset()
    for pos in range(0, len(payload), CHUNK_SIZE):
        await client.write_gatt_char(WRITE_UUID, payload[pos : pos + CHUNK_SIZE], response=False)
    try:
        await asyncio.wait_for(ack.window_event.wait(), timeout=timeout)
        return True
    except asyncio.TimeoutError:
        (_LOGGER.warning if warn else _LOGGER.debug)(
            "no ACK within %.1fs for command %s", timeout, payload[:8].hex())
        if warn:
            await asyncio.sleep(LATE_ACK_GRACE)
        return False


class FramePacer:
    """Frame i is due at start + i/fps.

    When sending falls more than one frame behind (a lost ACK costs
    ACK_TIMEOUT), the schedule is re-anchored instead of bursting the
    missed frames out back-to-back to catch up.
    """

    def __init__(self, fps: float, now: float):
        self.interval = 1.0 / fps
        self.next_due = now

    def delay_after_frame(self, now: float) -> float:
        self.next_due += self.interval
        behind = now - self.next_due
        if behind > self.interval:
            self.next_due = now
            return 0.0
        return max(0.0, self.next_due - now)


class PanelConnection:
    """One BLE connection to a panel.

    Persistent instances (keep-alive on) run a watchdog that reconnects after
    drops and, with an idle timeout, disconnects after a quiet period.
    Temporary instances serve a single service call. All BLE traffic goes
    through ``self.lock``.
    """

    def __init__(self, hass: HomeAssistant, address: str, *, power_off_after_play: bool = True,
                 idle_timeout: float = 0, persistent: bool = True):
        self.hass = hass
        self.address = address
        self.power_off_after_play = power_off_after_play
        self.idle_timeout = float(idle_timeout or 0)
        self.persistent = persistent
        self.client = None
        self.ack = AckManager()
        self.lock = asyncio.Lock()
        self._watchdog = None
        self._stopping = False
        self._backoff = BACKOFF_START
        self._last_used = 0.0
        self._play_task: asyncio.Task | None = None
        self._skip_power_off = False

    # ------------------------------------------------------------ state
    @property
    def connected(self) -> bool:
        return _client_connected(self.client)

    @property
    def playing(self) -> bool:
        return self._play_task is not None and not self._play_task.done()

    def _touch(self) -> None:
        self._last_used = self.hass.loop.time()

    def _ble_disconnected(self, client) -> None:
        """BLE stack callback: the link dropped. May run off the event loop."""
        _LOGGER.debug("BLE stack reported %s disconnected", self.address)
        if self.client is client:
            self.hass.loop.call_soon_threadsafe(
                lambda: set_status(self.hass, self.address, connected=False))

    # ------------------------------------------------------------ link
    async def connect(self) -> None:
        """Connect now; no-op if already connected. Caller must hold self.lock."""
        if self.connected:
            return
        await self._drop(quiet=True)
        device = ble_device(self.hass, self.address)
        client = await connect_client(device, self._ble_disconnected)
        try:
            await client.start_notify(NOTIFY_UUID, self.ack.handler)
        except BaseException:
            # the panel accepts ONE client: a connected-but-unstored client
            # would hold the slot and every retry would fail
            with contextlib.suppress(Exception):
                await client.disconnect()
            raise
        self.client = client
        self._backoff = BACKOFF_START
        self._touch()
        set_status(self.hass, self.address, connected=True)
        _LOGGER.info("connected to panel %s", self.address)
        if self.persistent:
            # invariant: an idle kept-alive panel is dark
            with contextlib.suppress(*LINK_ERRORS):
                await self._write(build_simple_command(CMD_POWER, b"\x00"), ACK_TIMEOUT_SIMPLE)

    async def _drop(self, quiet: bool = False) -> None:
        client, self.client = self.client, None
        if client is not None:
            with contextlib.suppress(Exception):
                await client.disconnect()
            if not quiet:
                _LOGGER.info("disconnected from panel %s", self.address)
        set_status(self.hass, self.address, connected=False)

    async def disconnect(self, stop_keep_alive: bool = True) -> None:
        """Stop any play (its normal power-off still runs), then drop the link."""
        if stop_keep_alive:
            self.stop_watchdog()
        self.cancel_play()
        async with self.lock:
            await self._drop()

    async def invalidate(self) -> None:
        """Drop a client that stopped working; the watchdog reconnects."""
        async with self.lock:
            await self._drop(quiet=True)
        _LOGGER.warning("connection to %s failed; it will be re-established", self.address)

    @contextlib.asynccontextmanager
    async def session(self):
        """Lock + live connection for a sequence of commands."""
        async with self.lock:
            await self.connect()
            try:
                yield self
            finally:
                self._touch()

    async def _write(self, payload: bytes, timeout: float, warn: bool = False) -> bool:
        return await write_command(self.client, payload, self.ack, timeout, warn)

    async def simple_command(self, cmd: int, data: bytes = b"") -> None:
        """One simple command (power, mode...). Caller holds self.lock (session)."""
        await self._write(build_simple_command(cmd, data), ACK_TIMEOUT_SIMPLE)

    # ------------------------------------------------------------ play
    async def play(self, frames, fps: float, repeat: int) -> bool:
        """Stream frames. Caller holds the session.

        Returns True when the clip finished, False when ``cancel_play()``
        stopped it. Cancelling the CALLER (script stopped, HA shutting down)
        still raises CancelledError after the panel has been switched off.
        """
        task = asyncio.ensure_future(self._stream(frames, fps, repeat))
        self._play_task = task
        set_status(self.hass, self.address, playing=True)
        try:
            await task
            return True
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
            return False
        finally:
            self._play_task = None
            set_status(self.hass, self.address, playing=False)

    def cancel_play(self, skip_power_off: bool = False) -> bool:
        """Stop a running play. skip_power_off: another play follows right away."""
        if not self.playing:
            return False
        self._skip_power_off = skip_power_off
        self._play_task.cancel()
        return True

    async def _stream(self, frames, fps: float, repeat: int) -> None:
        """Power on, DIY mode, frames at ``fps``, then power off (also when stopped)."""
        self._skip_power_off = False
        loop = asyncio.get_running_loop()
        try:
            await self._write(build_simple_command(CMD_POWER, b"\x01"), ACK_TIMEOUT_SIMPLE)
            await self._write(build_simple_command(CMD_DIY_MODE, b"\x01"), ACK_TIMEOUT_SIMPLE)
            # let a late ACK of the mode commands pass before the first frame
            await asyncio.sleep(SETTLE_AFTER_MODE)
            pacer = FramePacer(fps, loop.time())
            for _ in range(repeat):
                for png in frames:
                    for window in build_data_windows(png):
                        await self._write(window, ACK_TIMEOUT, warn=True)
                    self._touch()
                    pause = pacer.delay_after_frame(loop.time())
                    if pause:
                        await asyncio.sleep(pause)
        finally:
            if self.power_off_after_play and not self._skip_power_off and self.connected:
                # best effort; also runs when the play was cancelled or failed,
                # so an interrupted clip does not stay frozen on the panel
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(
                        self._write(build_simple_command(CMD_POWER, b"\x00"), ACK_TIMEOUT_SIMPLE),
                        POWER_OFF_TIMEOUT)

    # ------------------------------------------------------------ watchdog
    def start_watchdog(self) -> None:
        if not self.persistent:
            return
        self._stopping = False
        if self._watchdog is None or self._watchdog.done():
            # a BACKGROUND task: a tracked task would hold up HA's startup
            # (bootstrap waits for tracked tasks for up to 5 minutes)
            self._watchdog = self.hass.async_create_background_task(
                self._watch(), f"{DOMAIN} watchdog {self.address}")
            _LOGGER.debug("keep-alive watchdog started for %s", self.address)

    def stop_watchdog(self) -> None:
        self._stopping = True
        task, self._watchdog = self._watchdog, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            _LOGGER.debug("keep-alive watchdog stopped for %s", self.address)

    def _idle_expired(self) -> bool:
        return self.idle_timeout > 0 and self.hass.loop.time() - self._last_used >= self.idle_timeout

    async def _watch(self) -> None:
        while not self._stopping:
            if self.idle_timeout > 0:
                # idle mode: connect on demand, drop after a quiet period
                if not self.connected:
                    break
                if self._idle_expired() and not self.lock.locked():
                    async with self.lock:
                        if self._idle_expired():  # nothing used it meanwhile
                            _LOGGER.info("panel %s idle for %.0fs; disconnecting",
                                         self.address, self.idle_timeout)
                            await self._drop()
                            break
                await asyncio.sleep(min(CONN_CHECK_INTERVAL, self.idle_timeout))
                continue
            if not self.connected:
                try:
                    async with self.lock:
                        await self.connect()
                except asyncio.CancelledError:
                    raise
                except Exception as err:  # noqa: BLE001 - the keep-alive must never die
                    log = (_LOGGER.debug if isinstance(err, (*LINK_ERRORS, HomeAssistantError))
                           else _LOGGER.exception)
                    log("panel %s reconnect failed (%s); retry in %.0fs",
                        self.address, err, self._backoff)
                    await asyncio.sleep(self._backoff)
                    self._backoff = min(self._backoff * 2, BACKOFF_MAX)
                    continue
            await asyncio.sleep(CONN_CHECK_INTERVAL)
        if self._watchdog is asyncio.current_task():
            self._watchdog = None
