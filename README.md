# BLE Pixel Stream

Home Assistant custom integration that streams PNG frames live to an iPixel
Color BLE LED panel (64×16 `LED_BLE_*`), plus the dachshund walk-time
renderer that produces those frames.

The panel's own GIF player stutters on long GIFs and can restart the panel,
so this skips it: every frame is sent as a DIY-mode PNG at a pace that
Home Assistant controls. Clip length is not limited.

## Layout

| Path | What |
|---|---|
| `custom_components/ble_pixel_stream/` | the integration (copy to `/config/custom_components/`) |
| `scripts/dachshund_walk_gif.py` | renders the walk-time clip as PNG frames and/or a GIF |
| `scripts/gifenc_panel.py` | panel-friendly GIF encoder used for the GIF output |
| `tests/` | tests against a fake panel (`pytest-homeassistant-custom-component`) |

## Installing

**Marketplace** (Home Assistant 2026.11 and newer): open **Settings →
Marketplace**, add this repository as a custom repository (category
Integration), install **BLE Pixel Stream** and restart Home Assistant. The
repository must be public: Marketplace reads GitHub without access to
private repositories. Only `custom_components/ble_pixel_stream` is
installed; copy `scripts/` to the machine that renders the frames.

**Manual**: copy `custom_components/ble_pixel_stream` into
`/config/custom_components/` and restart Home Assistant.

## Typical automation

```yaml
- action: shell_command.render_walk     # runs dachshund_walk_gif.py --png-dir /config/www/walk_frames ...
- action: ble_pixel_stream.play
  data:
    frames_dir: /config/www/walk_frames  # fps comes from clip.json
    if_busy: replace
```

Renderer:

```bash
python3 dachshund_walk_gif.py --dogs jelly,peanut --minutes 90 \
    --png-dir /config/www/walk_frames --frames 500 --delay 120
```

`--scene christmas` adds falling snow, a snowman the dogs run past and a
tree that stays beside the time; `--scene auto` (the default) uses it from
1 December to 6 January, `--scene plain` never. The dogs have a 1 px black
outline, and the shimmer keeps running through the run-in and the fade-out.
The christmas scene ends with the camera tilting up into the night sky
and Santa's sleigh with two reindeer (Rudolph in front) flying past;
`--santa off` skips that. The finale needs about 34 frames, so use about
`--frames 106` at `--delay 250` to keep ~6 s for reading the time. With
fewer frames the clip is lengthened so the time is shown for at least 3 s.
`scripts/preview_led.py FRAMES_DIR out.gif` (needs Pillow) shows a clip as
the panel would.

`--delay` (ms per frame) is stored as `fps` in `clip.json` next to the
frames, and `play` uses it unless the call gives `fps`. `--out` (GIF) is now
optional. `--png-mode indexed` writes palette PNGs: 486 of 500 frames fit in
one BLE write instead of 227, but the panel's support for them is untested.

## Services

| Service | Fields |
|---|---|
| `play` | `frames_dir`, `fps` (optional), `repeat`, `if_busy` (`skip` / `replace` / `queue`), `address` |
| `stop` | `address` |
| `power` | `power`, `address` |
| `default_mode` | `address` |
| `connect` / `disconnect` | `address` |

`address` is needed only with several panels. `power` and `default_mode`
interrupt a playing clip instead of waiting for it.

## Options (Configure)

- **Keep the Bluetooth connection alive** (default on)
- **Disconnect after N idle seconds** (default 0 = never). With keep-alive
  on, connect when needed and let go after a quiet period. Use this when
  another integration (for example ha-ble-led-pixel-display) or the phone
  app also needs the panel: it accepts one connection at a time.
- **Switch the display off after a clip finishes** (default on), also
  after a stopped or failed clip.

## Running the tests

```bash
pip install pytest-homeassistant-custom-component
pytest
```

## Changelog

### 1.3.0

Fixes
- Options form ("Configure") could not open: its fields used a custom
  validator that Home Assistant cannot turn into a form.
- A stopped, cancelled or failed play left the panel lit on the last frame;
  the display is now switched off in every case (when that option is on).
- `disconnect` during a play crashed the play with an `AttributeError`; it
  now stops the play cleanly first.
- After a lost ACK (2 s freeze), the next frames were sent back-to-back to
  catch up. Now the timing restarts instead.
- A late ACK could be taken for the next frame's ACK. A short grace period
  now discards it.
- One-shot (no keep-alive) connections ignored the BLE stack's disconnect
  notice.

Changes
- Several panels: the single-panel limit is gone (services already took
  `address`); the sensors are per panel.
- Real entities: `binary_sensor.*_connected` (same entity id as before for
  the first panel) and a new `binary_sensor.*_playing`, attached to a
  device.
- `play`: `fps` defaults to the clip's `clip.json`, then 4; new `if_busy`;
  a skipped play is now a warning, not an info line.
- New `stop` service.
- New idle-timeout option.
- `frames_dir` must be under `/config/www` or in `allowlist_external_dirs`.
- `power` / `default_mode` interrupt a running play.
- Services are registered once at startup (`async_setup`), so automations
  validate even when no panel is loaded.
- Address fields are validated and normalized (`aabbccddeeff` works).
- Code split into `connection.py`, `binary_sensor.py`, `helpers.py`; one
  streaming path for kept-alive and one-shot connections.
