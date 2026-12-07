"""Validated local settings, with explicit opt-in for physical device operations."""
import json
import re
from pathlib import Path

DEFAULTS = {
    "format_version": "0.2", "mode": "local", "adapter": "offline", "transport": "stdio",
    "hardware_enabled": False, "xml_launch_enabled": False,
    "vendor_root": ".vendor/Gene-9660",
    "serial": {"port": None, "feature": None, "expected_serial": None},
}


def load_json(root: Path, relative: str) -> dict:
    value = json.loads((root / relative).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {relative}")
    return value


def load_settings(root: Path) -> dict:
    settings = load_json(root, "configs/default.json")
    local = root / "configs/local.json"
    if local.exists():
        overlay = load_json(root, "configs/local.json")
        if set(overlay) - set(DEFAULTS):
            raise ValueError("Unknown local configuration keys")
        if isinstance(settings.get("serial"), dict) and isinstance(overlay.get("serial"), dict):
            overlay["serial"] = {**settings["serial"], **overlay["serial"]}
        settings = {**settings, **overlay}
    if set(settings) != set(DEFAULTS):
        raise ValueError("Configuration keys do not match version 0.2")
    if settings["format_version"] != "0.2" or settings["mode"] != "local":
        raise ValueError("Unsupported configuration version/mode")
    if settings["transport"] != "stdio" or settings["adapter"] not in {"offline", "serial", "vendor_xml", "vendor_dotnet"}:
        raise ValueError("Unsupported transport or adapter")
    for key in ("hardware_enabled", "xml_launch_enabled"):
        if type(settings[key]) is not bool:
            raise ValueError(f"{key} must be a boolean")
    if settings["xml_launch_enabled"] and not settings["hardware_enabled"]:
        raise ValueError("XML launch requires hardware_enabled")
    if not isinstance(settings["vendor_root"], str) or not settings["vendor_root"]:
        raise ValueError("vendor_root must be a non-empty path")
    serial = settings["serial"]
    if not isinstance(serial, dict) or not {"port", "feature"} <= set(serial) or set(serial) - set(DEFAULTS["serial"]):
        raise ValueError("serial must contain port and feature, with optional expected_serial")
    serial.setdefault("expected_serial", None)
    if serial["port"] is not None and not isinstance(serial["port"], str):
        raise ValueError("serial.port must be a string or null")
    if serial["feature"] is not None and not isinstance(serial["feature"], dict):
        raise ValueError("serial.feature must be an object or null")
    if serial["port"] is not None:
        if not re.fullmatch(r"COM[1-9][0-9]*", serial["port"], re.IGNORECASE):
            raise ValueError("serial.port must name an explicit Windows COM port")
        serial["port"] = serial["port"].upper()
    if serial["expected_serial"] is not None and (
        not isinstance(serial["expected_serial"], str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", serial["expected_serial"])
    ):
        raise ValueError("serial.expected_serial must contain 1..64 serial-number characters")
    vendor = Path(settings["vendor_root"])
    settings["vendor_root"] = str((vendor if vendor.is_absolute() else root / vendor).resolve())
    return settings


def configured_target(settings: dict) -> dict:
    serial = settings["serial"]
    if not serial["port"] or not serial.get("expected_serial"):
        raise ValueError("Configure serial.port and serial.expected_serial for this Gene-9660 instrument")
    return {"port": serial["port"], "expected_serial": serial["expected_serial"]}
