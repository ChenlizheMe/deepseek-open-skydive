"""Enumerate endpoint metadata without probing formats or opening an audio stream."""

import hashlib
import re
import sys
from collections import Counter
from dataclasses import dataclass, field

from .agent import UserError

WINDOWS = sys.platform == "win32"
_LEGACY_HOST = re.compile(
    r"\s+·\s+(?:Windows )?(?:WASAPI|MME|DirectSound|WDM-KS)(?: \(\d+\))?$", re.IGNORECASE
)
_DEFAULT_ALIASES = {
    "microsoft sound mapper - input",
    "microsoft sound mapper - output",
    "primary sound capture driver",
    "primary sound driver",
    "主声音捕获驱动程序",
    "主声音驱动程序",
}


@dataclass(frozen=True)
class Endpoint:
    key: str
    name: str
    default: bool = False
    address: object = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class Devices:
    inputs: tuple[Endpoint, ...] = ()
    outputs: tuple[Endpoint, ...] = ()


def display_names(endpoints):
    """Disambiguate equal friendly names without showing backend names or hardware IDs."""
    counts = Counter(item.name for item in endpoints)
    suffixes = Counter()
    names = {}
    for item in endpoints:
        suffixes[item.name] += 1
        suffix = f" ({suffixes[item.name]})" if counts[item.name] > 1 else ""
        names[item.key] = item.name + suffix
    return names


def clean_name(name):
    name = " ".join(name.replace("\x00", "").split())
    folded = name.casefold()
    if not name or folded in _DEFAULT_ALIASES or "\ufffd" in name:
        return ""
    if folded.startswith(("@", "\\\\?\\")) or "@system32" in folded:
        return ""
    return name


def resolve(key, endpoints):
    """Migrate an old PortAudio label only when the physical endpoint is unambiguous."""
    if not key or any(item.key == key for item in endpoints):
        return key
    if key.startswith("wasapi:"):
        return key
    old_name = _LEGACY_HOST.sub("", key)
    normalized = " ".join(old_name.split()).casefold()
    if normalized in _DEFAULT_ALIASES:
        return ""
    matches = [item.key for item in endpoints if item.name.casefold() == normalized]
    # Legacy Windows MME names were truncated to 31 characters.
    if not matches and len(old_name) == 31 and "MME" in key:
        matches = [item.key for item in endpoints if item.name.casefold().startswith(normalized)]
    return matches[0] if len(matches) == 1 else key


def selected_input(key, devices):
    key = resolve(key, devices.inputs)
    for item in devices.inputs:
        if item.key == key or (not key and item.default):
            return item
    if not key:
        raise UserError("系统默认麦克风不可用，请在设置中选择麦克风")
    raise UserError("所选麦克风未连接，请重新连接或在设置中更换")


def _wasapi_endpoints(ffi, records, count):
    endpoints = {}
    for i in range(count):
        record = records[i]
        name = clean_name(ffi.string(record.name).decode("utf-8", errors="replace"))
        if not name:
            continue
        # WASAPI stores a zero-terminated UTF-16 endpoint ID in the ma_device_id
        # union. Ignore unused padding and copy the ID before releasing the context.
        address = ffi.new("ma_device_id *", record.id)
        raw = bytes(ffi.buffer(address)).decode("utf-16-le", "ignore").partition("\x00")[0]
        if not raw:
            continue
        key = "wasapi:" + hashlib.blake2s(raw.encode(), digest_size=12).hexdigest()
        endpoints[key] = Endpoint(key, name, bool(record.isDefault), address)
    return tuple(sorted(endpoints.values(), key=lambda item: (item.name.casefold(), item.key)))


def wasapi_devices():
    """One fresh, WASAPI-only snapshot. No PortAudio cache, global reset or format probes."""
    import miniaudio as ma

    ffi, lib = ma.ffi, ma.lib
    context = ffi.new("ma_context *")
    backends = ffi.new("ma_backend[]", [ma.Backend.WASAPI.value])
    if lib.ma_context_init(backends, 1, ffi.NULL, context) != lib.MA_SUCCESS:
        raise UserError("无法连接 Windows 音频服务")
    try:
        outputs = ffi.new("ma_device_info **")
        output_count = ffi.new("ma_uint32 *")
        inputs = ffi.new("ma_device_info **")
        input_count = ffi.new("ma_uint32 *")
        result = lib.ma_context_get_devices(context, outputs, output_count, inputs, input_count)
        if result != lib.MA_SUCCESS:
            raise UserError("无法读取 Windows 音频设备")
        return Devices(
            _wasapi_endpoints(ffi, inputs[0], input_count[0]),
            _wasapi_endpoints(ffi, outputs[0], output_count[0]),
        )
    finally:
        lib.ma_context_uninit(context)


def portaudio_devices():
    """Retain macOS/X11 preference keys while hiding duplicate backend views."""
    import sounddevice as sd

    hosts = sd.query_hostapis()
    records = sd.query_devices()

    def endpoints(direction):
        result = []
        seen = Counter()
        aliases = {}
        for index, record in enumerate(records):
            if record.get(f"max_{direction}_channels", 0) <= 0:
                continue
            name = clean_name(record["name"])
            if not name or name.casefold() in {"default", "sysdefault", "null"}:
                continue
            host = hosts[record["hostapi"]]
            backend = host["name"]
            # Device labels can repeat on one API for two real endpoints.
            if aliases.setdefault(name, backend) != backend:
                continue
            seen[name] += 1
            key = f"{name}  ·  {backend}"
            if seen[name] > 1:
                key += f" ({seen[name]})"
            default = index == host.get(f"default_{direction}_device")
            result.append(Endpoint(key, name, default, index))
        return tuple(result)

    return Devices(endpoints("input"), endpoints("output"))


def enumerate_devices():
    return wasapi_devices() if WINDOWS else portaudio_devices()
