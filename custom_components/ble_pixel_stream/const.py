DOMAIN = "ble_pixel_stream"

# options (Configure...)
OPT_KEEP_CONNECTION = "keep_connection"
OPT_POWER_OFF_AFTER_PLAY = "power_off_after_play"
OPT_IDLE_TIMEOUT = "idle_timeout"

DEFAULT_OPTIONS = {
    OPT_KEEP_CONNECTION: True,
    OPT_POWER_OFF_AFTER_PLAY: True,
    # seconds a kept-alive connection may sit unused before it is dropped
    # (0 = keep it forever). Non-zero frees the panel for the phone app or
    # another integration between plays.
    OPT_IDLE_TIMEOUT: 0,
}

# play
DEFAULT_FPS = 4.0
MIN_FPS = 0.5
MAX_FPS = 20.0
CLIP_META = "clip.json"  # optional metadata written by the frame renderer

IF_BUSY_SKIP = "skip"
IF_BUSY_REPLACE = "replace"
IF_BUSY_QUEUE = "queue"

# the connected sensor keeps its pre-1.3 entity id
CONNECTED_ENTITY_ID = "binary_sensor.ble_pixel_stream_connected"
PLAYING_ENTITY_ID = "binary_sensor.ble_pixel_stream_playing"


def signal_status(address: str) -> str:
    """Dispatcher signal fired when a panel's connected/playing state changes."""
    return f"{DOMAIN}_status_{address}"
