"""Integration tests against a fake panel."""

import asyncio
import json

import pytest
import probatio
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv

from custom_components.ble_pixel_stream import connection
from custom_components.ble_pixel_stream.const import DOMAIN
from custom_components.ble_pixel_stream.protocol import CMD_DIY_MODE, CMD_POWER

from .conftest import ADDR, ADDR2, setup_panel

ON, OFF = (CMD_POWER, b"\x01"), (CMD_POWER, b"\x00")
DIY = (CMD_DIY_MODE, b"\x01")


async def _wait(cond, timeout=3.0):
    for _ in range(int(timeout / 0.01)):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


async def test_setup_connects_and_creates_sensors(hass, panel):
    await setup_panel(hass)
    await _wait(lambda: panel.connects == 1)
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.ble_pixel_stream_connected").state == "on"
    assert hass.states.get("binary_sensor.ble_pixel_stream_playing").state == "off"
    assert panel.commands() == [OFF]  # idle kept-alive panel is dark


async def test_play_uses_clip_fps_and_powers_off(hass, panel, frames_dir):
    (frames_dir / "clip.json").write_text(json.dumps({"fps": 20}))
    await setup_panel(hass)
    loop = hass.loop
    t0 = loop.time()
    await hass.services.async_call(DOMAIN, "play", {"frames_dir": str(frames_dir), "repeat": 2},
                                   blocking=True)
    elapsed = loop.time() - t0
    assert len(panel.frames()) == 8
    assert panel.commands() == [OFF, ON, DIY, OFF]  # dark on connect, then the play
    assert 0.35 < elapsed < 2.0  # 8 frames at 20 fps (+ mode settle), not at 4 fps
    assert hass.states.get("binary_sensor.ble_pixel_stream_playing").state == "off"


async def test_options_form_serializes_and_saves(hass, panel):
    entry = await setup_panel(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "form"
    # what the frontend view does; a custom validator function fails here
    fields = probatio.to_field_list(result["data_schema"], custom_serializer=cv.custom_serializer)
    assert {f["name"] for f in fields} == {"keep_connection", "idle_timeout", "power_off_after_play"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"keep_connection": False, "power_off_after_play": False, "idle_timeout": 30})
    assert result["type"] == "create_entry"
    assert entry.options == {"keep_connection": False, "power_off_after_play": False,
                             "idle_timeout": 30}


async def _start_play(hass, frames_dir, **data):
    task = hass.async_create_task(hass.services.async_call(
        DOMAIN, "play", {"frames_dir": str(frames_dir), "fps": 2, "repeat": 10, **data},
        blocking=True))
    await _wait(lambda: hass.states.get("binary_sensor.ble_pixel_stream_playing").state == "on")
    return task


async def test_stop_interrupts_and_powers_off(hass, panel, frames_dir):
    await setup_panel(hass)
    task = await _start_play(hass, frames_dir)
    await hass.services.async_call(DOMAIN, "stop", {}, blocking=True)
    await asyncio.wait_for(task, 2)
    assert panel.commands()[-1] == OFF
    assert len(panel.frames()) < 40


async def test_disconnect_during_play_is_clean(hass, panel, frames_dir):
    await setup_panel(hass)
    task = await _start_play(hass, frames_dir)
    await hass.services.async_call(DOMAIN, "disconnect", {}, blocking=True)
    await asyncio.wait_for(task, 2)  # no AttributeError / unhandled error
    assert panel.commands()[-1] == OFF  # switched off before the link went
    assert hass.states.get("binary_sensor.ble_pixel_stream_connected").state == "off"


async def test_cancelled_caller_still_powers_off(hass, panel, frames_dir):
    await setup_panel(hass)
    task = await _start_play(hass, frames_dir)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert panel.commands()[-1] == OFF


async def test_busy_skip_replace_queue(hass, panel, frames_dir):
    await setup_panel(hass)
    first = await _start_play(hass, frames_dir)
    # skip (default): returns at once, the first keeps playing
    await hass.services.async_call(DOMAIN, "play", {"frames_dir": str(frames_dir)}, blocking=True)
    assert not first.done()
    # replace: first stops WITHOUT powering off, second plays to the end
    n_off = panel.commands().count(OFF)
    await hass.services.async_call(
        DOMAIN, "play", {"frames_dir": str(frames_dir), "fps": 20, "if_busy": "replace"},
        blocking=True)
    assert first.done() and first.exception() is None
    assert panel.commands().count(OFF) == n_off + 1  # only the second play's power-off
    # queue: waits for the running play, then plays
    third = await _start_play(hass, frames_dir)
    frames_before = len(panel.frames())
    queued = hass.async_create_task(hass.services.async_call(
        DOMAIN, "play", {"frames_dir": str(frames_dir), "fps": 20, "if_busy": "queue"},
        blocking=True))
    await asyncio.sleep(0.2)
    assert not queued.done()
    await hass.services.async_call(DOMAIN, "stop", {}, blocking=True)
    await asyncio.wait_for(asyncio.gather(third, queued), 3)
    assert len(panel.frames()) >= frames_before + 4


async def test_power_interrupts_play(hass, panel, frames_dir):
    await setup_panel(hass)
    task = await _start_play(hass, frames_dir)
    await asyncio.wait_for(
        hass.services.async_call(DOMAIN, "power", {"power": "off"}, blocking=True), 2)
    await asyncio.wait_for(task, 2)
    assert panel.commands()[-1] == OFF


async def test_path_outside_allowlist_is_refused(hass, panel, tmp_path):
    await setup_panel(hass)
    hass.config.allowlist_external_dirs = set()
    with pytest.raises(HomeAssistantError, match="allowed directory"):
        await hass.services.async_call(DOMAIN, "play", {"frames_dir": str(tmp_path)},
                                       blocking=True)


async def test_one_shot_mode(hass, panel, frames_dir):
    await setup_panel(hass, keep_connection=False)
    await hass.async_block_till_done()
    assert panel.connects == 0
    await hass.services.async_call(DOMAIN, "play", {"frames_dir": str(frames_dir), "fps": 20},
                                   blocking=True)
    assert panel.connects == 1 and panel.disconnects == 1
    assert panel.commands() == [ON, DIY, OFF]  # no extra power-off on connect
    with pytest.raises(HomeAssistantError, match="Keep-alive is disabled"):
        await hass.services.async_call(DOMAIN, "connect", {}, blocking=True)


async def test_idle_timeout_connects_on_demand(hass, panel, frames_dir, monkeypatch):
    monkeypatch.setattr(connection, "CONN_CHECK_INTERVAL", 0.05)
    await setup_panel(hass, idle_timeout=1)
    await asyncio.sleep(0.1)
    assert panel.connects == 0  # no connection until it is needed
    await hass.services.async_call(DOMAIN, "play", {"frames_dir": str(frames_dir), "fps": 20},
                                   blocking=True)
    assert hass.states.get("binary_sensor.ble_pixel_stream_connected").state == "on"
    await _wait(lambda: panel.disconnects == 1, timeout=3)
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.ble_pixel_stream_connected").state == "off"


async def test_watchdog_reconnects_after_drop(hass, panel, monkeypatch):
    monkeypatch.setattr(connection, "CONN_CHECK_INTERVAL", 0.05)
    await setup_panel(hass)
    await _wait(lambda: panel.connects == 1)
    client = panel.clients[0]
    client.is_connected = False
    client._disconnected_callback(client)
    await _wait(lambda: panel.connects == 2)


async def test_two_panels(hass, panel, frames_dir):
    await setup_panel(hass, ADDR)
    await setup_panel(hass, ADDR2)
    assert hass.states.get("binary_sensor.ble_pixel_stream_connected") is not None
    assert hass.states.get("binary_sensor.ble_pixel_stream_connected_2") is not None
    with pytest.raises(HomeAssistantError, match="Several panels"):
        await hass.services.async_call(DOMAIN, "play", {"frames_dir": str(frames_dir)},
                                       blocking=True)
    await hass.services.async_call(
        DOMAIN, "play", {"frames_dir": str(frames_dir), "fps": 20, "address": "aabbccddee02"},
        blocking=True)


async def test_unload_stops_everything(hass, panel, frames_dir):
    entry = await setup_panel(hass)
    task = await _start_play(hass, frames_dir)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await asyncio.wait_for(task, 2)
    assert panel.commands()[-1] == OFF
    assert hass.services.has_service(DOMAIN, "play")  # registered in async_setup


async def test_config_flow_manual_address(hass):
    hass.config.components.add("bluetooth")
    from unittest.mock import patch
    with patch("custom_components.ble_pixel_stream.config_flow.bluetooth."
               "async_discovered_service_info", return_value=[]), \
         patch("custom_components.ble_pixel_stream.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        assert result["type"] == "form"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"manual_address": "nonsense"})
        assert result["errors"] == {"manual_address": "invalid_address"}
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"manual_address": "aa-bb-cc-dd-ee-03"})
        assert result["type"] == "create_entry"
        assert result["data"]["address"] == "AA:BB:CC:DD:EE:03"


def test_pacer_reanchors_after_stall():
    p = connection.FramePacer(10, now=0.0)
    assert p.delay_after_frame(0.02) == pytest.approx(0.08)
    # a 2 s ACK stall: no burst of catch-up frames, the next frame is due a
    # full interval later
    assert p.delay_after_frame(2.1) == 0.0
    assert p.delay_after_frame(2.12) == pytest.approx(0.08)


async def test_short_play_still_reports_playing(hass, panel, frames_dir):
    await setup_panel(hass)
    seen = []
    hass.bus.async_listen("state_changed", lambda e: seen.append(e.data["new_state"].state)
                          if e.data["entity_id"] == "binary_sensor.ble_pixel_stream_playing" else None)
    await hass.services.async_call(DOMAIN, "play", {"frames_dir": str(frames_dir), "fps": 20},
                                   blocking=True)
    await hass.async_block_till_done()
    assert seen == ["on", "off"]
