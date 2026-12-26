"""Cross-platform audio input device & 3.5mm jack detection (Linux, macOS, Windows)."""

from __future__ import annotations

from dataclasses import dataclass, field
import platform
import re
import shutil
import subprocess
from typing import Optional

import sounddevice as sd


CANDIDATE_SAMPLE_RATES = (44100, 48000, 88200, 96000, 192000)


@dataclass
class AudioInputDevice:
    """Represents a sounddevice-accessible audio input device."""

    index: int
    name: str
    hostapi: str
    max_input_channels: int
    default_samplerate: int
    is_default: bool
    supported_samplerates: list[int] = field(default_factory=list)


@dataclass
class PactlPort:
    """Represents a single port on a PulseAudio/PipeWire source."""

    name: str
    description: str
    availability: str  # "available", "not available", "unknown"


@dataclass
class PactlSourceInfo:
    """Parsed source information from `pactl list sources`."""

    name: str
    description: str
    driver: str
    active_port: Optional[str]
    ports: list[PactlPort] = field(default_factory=list)


@dataclass
class JackDetectionStatus:
    """Summary of external mic / 3.5mm jack detection across platforms."""

    status: str  # "external_active", "external_available", "internal_only", "unknown"
    summary: str
    active_port: Optional[str] = None
    source_name: Optional[str] = None
    has_noise_filter: bool = False
    hints: list[str] = field(default_factory=list)


def get_supported_samplerates(device_index: int, channels: int = 1) -> list[int]:
    """Probe which standard sample rates are supported by an input device."""
    supported: list[int] = []
    for rate in CANDIDATE_SAMPLE_RATES:
        try:
            sd.check_input_settings(
                device=device_index,
                channels=channels,
                samplerate=rate,
            )
            supported.append(rate)
        except Exception:
            continue
    return supported


def resolve_sample_rate(device_index: Optional[int], requested_rate: int = 48000) -> int:
    """Return requested_rate if supported by device, else fall back to device default."""
    try:
        sd.check_input_settings(device=device_index, channels=1, samplerate=requested_rate)
        return requested_rate
    except Exception:
        pass

    devices = sd.query_devices()
    idx = sd.default.device[0] if device_index is None else device_index
    if idx is not None and 0 <= idx < len(devices):
        default_sr = int(devices[idx].get("default_samplerate", 44100))
        for candidate in [default_sr, *CANDIDATE_SAMPLE_RATES]:
            try:
                sd.check_input_settings(device=idx, channels=1, samplerate=candidate)
                return candidate
            except Exception:
                continue
    return 44100


def list_input_devices(probe_rates: bool = True) -> list[AudioInputDevice]:
    """List all audio input devices visible to PortAudio/sounddevice."""
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    default_input = sd.default.device[0]

    result: list[AudioInputDevice] = []
    for idx, dev in enumerate(devices):
        max_in = int(dev.get("max_input_channels", 0))
        if max_in <= 0:
            continue

        hostapi_idx = int(dev.get("hostapi", 0))
        hostapi_name = (
            hostapis[hostapi_idx]["name"]
            if 0 <= hostapi_idx < len(hostapis)
            else "Unknown"
        )
        default_sr = int(dev.get("default_samplerate", 44100))
        rates = get_supported_samplerates(idx, channels=1) if probe_rates else [default_sr]
        if not rates and default_sr:
            rates = [default_sr]

        result.append(
            AudioInputDevice(
                index=idx,
                name=str(dev.get("name", f"Device {idx}")),
                hostapi=str(hostapi_name),
                max_input_channels=max_in,
                default_samplerate=default_sr,
                is_default=(idx == default_input),
                supported_samplerates=rates,
            )
        )
    return result


def parse_pactl_sources(raw_output: str) -> list[PactlSourceInfo]:
    """Parse `pactl list sources` output into structured source info."""
    sources: list[PactlSourceInfo] = []
    current: Optional[PactlSourceInfo] = None
    in_ports_section = False

    port_re = re.compile(r"^\s{2,}([^\s:]+):\s*(.+?)\s*\((.+)\)\s*$")
    avail_re = re.compile(r"availability unknown|not available|available", re.IGNORECASE)

    for line in raw_output.splitlines():
        if line.startswith("Source #"):
            if current is not None:
                sources.append(current)
            current = PactlSourceInfo(
                name="",
                description="",
                driver="",
                active_port=None,
            )
            in_ports_section = False
            continue

        if current is None:
            continue

        stripped = line.strip()
        if stripped.startswith("Name:"):
            current.name = stripped.split(":", 1)[1].strip()
            in_ports_section = False
        elif stripped.startswith("Description:"):
            current.description = stripped.split(":", 1)[1].strip()
            in_ports_section = False
        elif stripped.startswith("Driver:"):
            current.driver = stripped.split(":", 1)[1].strip()
            in_ports_section = False
        elif stripped.startswith("Active Port:"):
            current.active_port = stripped.split(":", 1)[1].strip()
            in_ports_section = False
        elif stripped == "Ports:":
            in_ports_section = True
        elif in_ports_section:
            if not line.startswith("\t\t") and not line.startswith("        "):
                in_ports_section = False
                continue
            match = port_re.match(line)
            if match:
                port_name, port_desc, meta = match.groups()
                avail_match = avail_re.search(meta)
                if avail_match:
                    avail_raw = avail_match.group(0).lower()
                    if "not available" in avail_raw:
                        availability = "not available"
                    elif "unknown" in avail_raw:
                        availability = "unknown"
                    else:
                        availability = "available"
                else:
                    availability = "unknown"
                current.ports.append(
                    PactlPort(
                        name=port_name,
                        description=port_desc,
                        availability=availability,
                    )
                )

    if current is not None:
        sources.append(current)
    return sources


def _is_external_port(port_name: str) -> bool:
    lowered = port_name.lower()
    if "internal" in lowered:
        return False
    return any(
        token in lowered
        for token in (
            "analog-input-mic",
            "front-mic",
            "rear-mic",
            "headset-mic",
            "headphone-mic",
            "linein",
            "line-in",
            "external",
        )
    )


def _detect_via_sounddevice_fallback(lang: str) -> JackDetectionStatus:
    """Cross-platform fallback using sounddevice device names (macOS, Windows, ALSA)."""
    devices = list_input_devices(probe_rates=False)
    default_dev = next((d for d in devices if d.is_default), devices[0] if devices else None)
    if default_dev is None:
        return JackDetectionStatus(
            status="unknown",
            summary=(
                "No audio input devices found."
                if lang == "en"
                else "Tidak ada perangkat input audio yang ditemukan."
            ),
        )

    lowered = default_dev.name.lower()
    is_external = any(
        tok in lowered for tok in ("external", "line in", "line-in", "headset", "usb", "jack")
    )
    is_internal = any(tok in lowered for tok in ("internal", "built-in", "array", "macbook"))

    if is_external and not is_internal:
        return JackDetectionStatus(
            status="external_active",
            summary=(
                f"External input active ({default_dev.name})."
                if lang == "en"
                else f"Input eksternal aktif ({default_dev.name})."
            ),
            source_name=default_dev.name,
        )

    hints = (
        [
            "If using a 3.5mm TRRS combo jack, add a 1–5 kOhm resistor between Mic & Ground for detection.",
            "Ensure copper probe wires have their enamel insulation scraped/burned off.",
        ]
        if lang == "en"
        else [
            "Port combo laptop (TRRS) butuh beban impedansi ~1 kOhm - 5 kOhm antara jalur Mic & Ground agar jack terdeteksi.",
            "Pastikan ujung kawat tembaga sudah dikerik/dibakar lapisan enamel-nya.",
        ]
    )

    if is_internal:
        return JackDetectionStatus(
            status="internal_only",
            summary=(
                f"Default input appears to be Internal Mic ({default_dev.name})."
                if lang == "en"
                else f"Input default terdeteksi sebagai Internal Mic ({default_dev.name})."
            ),
            source_name=default_dev.name,
            hints=hints,
        )

    return JackDetectionStatus(
        status="unknown",
        summary=(
            f"Active input on {platform.system()}: {default_dev.name}."
            if lang == "en"
            else f"Input aktif di {platform.system()}: {default_dev.name}."
        ),
        source_name=default_dev.name,
        hints=hints,
    )


def detect_jack_status(lang: str = "en") -> JackDetectionStatus:
    """Detect whether External Mic/Jack or Internal Mic is active (cross-platform)."""
    if platform.system() != "Linux" or shutil.which("pactl") is None:
        return _detect_via_sounddevice_fallback(lang)

    try:
        proc = subprocess.run(
            ["pactl", "list", "sources"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except Exception:
        return _detect_via_sounddevice_fallback(lang)

    if proc.returncode != 0:
        return _detect_via_sounddevice_fallback(lang)

    sources = parse_pactl_sources(proc.stdout)
    mic_sources = [s for s in sources if not s.name.endswith(".monitor")]
    if not mic_sources:
        return _detect_via_sounddevice_fallback(lang)

    # Match the actual default source from PipeWire/PulseAudio when available
    default_source_name = ""
    try:
        def_proc = subprocess.run(
            ["pactl", "get-default-source"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if def_proc.returncode == 0:
            default_source_name = def_proc.stdout.strip()
    except Exception:
        pass

    primary = next((s for s in mic_sources if s.name == default_source_name), None)
    if primary is None:
        primary = next((s for s in mic_sources if s.ports), mic_sources[0])

    # Check noise-suppression / echo-cancellation only on the active source (avoid false alerts from unused filters)
    active_meta = (primary.name + " " + primary.description).lower()
    has_noise_filter = any(
        key in active_meta for key in ("echo-cancel", "rnnoise", "noise", "suppress")
    )
    active = primary.active_port or ""

    if active and _is_external_port(active):
        return JackDetectionStatus(
            status="external_active",
            summary=(
                f"External Mic / Jack ACTIVE ({active})."
                if lang == "en"
                else f"External Mic / Jack AKTIF ({active})."
            ),
            active_port=active,
            source_name=primary.name,
            has_noise_filter=has_noise_filter,
            hints=[
                "Disable OS noise suppression / echo cancellation if non-speech signals are attenuated."
                if lang == "en"
                else "Matikan noise suppression / echo cancellation jika sinyal non-suara teredam."
            ],
        )

    available_ext = [
        p for p in primary.ports if _is_external_port(p.name) and p.availability == "available"
    ]
    if available_ext:
        port_name = available_ext[0].name
        return JackDetectionStatus(
            status="external_available",
            summary=(
                f"External Mic available ({port_name}), but active port is '{active}'."
                if lang == "en"
                else f"External Mic terdeteksi tersedia ({port_name}), tetapi port aktif masih '{active}'."
            ),
            active_port=active,
            source_name=primary.name,
            has_noise_filter=has_noise_filter,
            hints=[
                (
                    f"Switch port manually: pactl set-source-port {primary.name} {port_name}"
                    if lang == "en"
                    else f"Pindahkan port secara manual: pactl set-source-port {primary.name} {port_name}"
                )
            ],
        )

    return JackDetectionStatus(
        status="internal_only",
        summary=(
            f"Still using Internal Mic ({active or 'default'}). External Mic/Jack not detected."
            if lang == "en"
            else f"Masih menggunakan Internal Mic ({active or 'default'}). External Mic/Jack belum terdeteksi."
        ),
        active_port=active or None,
        source_name=primary.name,
        has_noise_filter=has_noise_filter,
        hints=(
            [
                "TRRS combo jacks often need a 1–5 kOhm resistor between Mic & Ground to detect the plug.",
                "Ensure copper probe tips have their enamel insulation scraped/burned off.",
            ]
            if lang == "en"
            else [
                "Port combo laptop (TRRS) butuh beban impedansi ~1 kOhm - 5 kOhm antara jalur Mic & Ground agar jack terdeteksi.",
                "Pastikan ujung kawat tembaga sudah dikerik/dibakar lapisan enamel-nya.",
            ]
        ),
    )
