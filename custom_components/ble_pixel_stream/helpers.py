"""Small validators shared by the config flow and the services."""

import re

_MAC_RE = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")


def normalize_address(raw) -> str | None:
    """'AA:BB:CC:DD:EE:FF', 'aabbccddeeff', 'AA-BB-...' -> 'AA:BB:..'; None if invalid."""
    if raw is None:
        return None
    text = str(raw).strip().upper().replace("-", ":").replace("_", ":")
    if _MAC_RE.match(text):
        return text
    bare = text.replace(":", "")
    if re.fullmatch(r"[0-9A-F]{12}", bare):
        return ":".join(bare[i : i + 2] for i in range(0, 12, 2))
    return None


def to_bool(value) -> bool:
    """Accept bool, 0/1 or on/off/true/false/yes/no; anything else is an error."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("on", "true", "1", "yes"):
            return True
        if v in ("off", "false", "0", "no"):
            return False
    raise ValueError(f"expected on/off, got {value!r}")
