"""Full-duplex active stimulus-response lock-in prober via 3.5 mm TRRS jack.

Inspired by smartphone 3.5 mm audio-jack acoustic sensing (Chan et al.,
"Performing tympanometry using smartphones", Communications Medicine, 2022,
PMC9203539): outputs a known sine stimulus on Headphone Left/Right (Tip/Ring 1)
while simultaneously recording on Mic (Sleeve) and measuring quadrature lock-in
amplitude, attenuation/gain, phase, and SNR at the stimulus frequency.

Note on Phase:
    Because computer audio stacks (ALSA/PipeWire/CoreAudio/WASAPI) introduce an
    uncalibrated ADC+DAC round-trip group delay (typically 10-100 ms), absolute
    phase values reflect loop latency rather than circuit phase alone; compare
    phase differences across frequencies or against a direct loopback reference.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Optional, Sequence

import numpy as np
import sounddevice as sd


DB_FLOOR = -100.0


@dataclass
class ToneProbeResult:
    """Quadrature lock-in measurement for a single active stimulus frequency."""

    freq_hz: float
    tx_dbfs: float
    rx_dbfs: float
    gain_db: float
    phase_deg: float
    noise_floor_db: float
    snr_db: float


def _amp_to_db(amp: float) -> float:
    if amp <= 0.0:
        return DB_FLOOR
    return max(DB_FLOOR, 20.0 * math.log10(amp))


def synthesize_stimulus(
    freq_hz: float,
    duration_sec: float,
    sample_rate: int,
    tx_amp: float = 0.4,
) -> np.ndarray:
    """Generate a cosine stimulus waveform with smooth 15 ms raised-cosine ramps."""
    n = max(64, int(round(duration_sec * sample_rate)))
    t = np.arange(n, dtype=np.float64) / sample_rate
    sig = tx_amp * np.cos(2.0 * np.pi * freq_hz * t)
    ramp = min(int(round(0.015 * sample_rate)), n // 6)
    if ramp > 1:
        win = 0.5 * (1.0 - np.cos(np.pi * np.arange(ramp) / ramp))
        sig[:ramp] *= win
        sig[-ramp:] *= win[::-1]
    return sig.astype(np.float32)


def measure_lockin_response(
    rx_samples: np.ndarray,
    sample_rate: int,
    freq_hz: float,
    tx_amp: float = 0.4,
    trim_sec: float = 0.04,
) -> ToneProbeResult:
    """Compute quadrature lock-in amplitude, gain, phase, and signed SNR at ``freq_hz``."""
    arr = np.asarray(rx_samples, dtype=np.float64)
    if arr.ndim > 1:
        arr = np.mean(arr, axis=1)

    trim = min(int(round(trim_sec * sample_rate)), arr.size // 4)
    core = arr[trim : arr.size - trim] if trim > 0 else arr
    if core.size < 32 or sample_rate <= 0:
        tx_db = _amp_to_db(tx_amp)
        return ToneProbeResult(freq_hz, tx_db, DB_FLOOR, DB_FLOOR - tx_db, 0.0, DB_FLOOR, 0.0)

    core = core - float(np.mean(core))
    t = (np.arange(core.size, dtype=np.float64) + trim) / sample_rate
    win = np.hanning(core.size)
    win_mean = float(np.mean(win)) or 1.0

    phasor = (2.0 / win_mean) * np.mean(core * win * np.exp(-1j * 2.0 * np.pi * freq_hz * t))
    rx_amp = float(np.abs(phasor))
    phase_deg = float(np.degrees(np.angle(phasor)))

    tx_db = _amp_to_db(tx_amp)
    rx_db = _amp_to_db(rx_amp)
    gain_db = rx_db - tx_db

    spec = (2.0 / float(np.sum(win))) * np.abs(np.fft.rfft(core * win))
    freqs = np.fft.rfftfreq(core.size, d=1.0 / sample_rate)
    local_mask = (np.abs(freqs - freq_hz) >= 12.0) & (np.abs(freqs - freq_hz) <= 150.0)
    if not np.any(local_mask):
        local_mask = freqs >= 20.0
    floor_amp = float(np.median(spec[local_mask])) if np.any(local_mask) else 0.0
    floor_db = _amp_to_db(floor_amp)
    # Keep signed SNR so signals buried below the noise floor report negative dB honestly
    snr_db = rx_db - floor_db

    return ToneProbeResult(
        freq_hz=round(freq_hz, 2),
        tx_dbfs=round(tx_db, 2),
        rx_dbfs=round(rx_db, 2),
        gain_db=round(gain_db, 2),
        phase_deg=round(phase_deg, 1),
        noise_floor_db=round(floor_db, 2),
        snr_db=round(snr_db, 1),
    )


def _resolve_device_pair(
    in_device: Optional[int],
    out_device: Optional[int],
) -> tuple[Optional[int], Optional[int]]:
    """Resolve an explicit (input, output) device pair for PortAudio full-duplex I/O."""
    default_pair = sd.default.device
    def_in = default_pair[0] if isinstance(default_pair, (tuple, list)) and len(default_pair) >= 2 else None
    def_out = default_pair[1] if isinstance(default_pair, (tuple, list)) and len(default_pair) >= 2 else None
    return (
        in_device if in_device is not None else def_in,
        out_device if out_device is not None else def_out,
    )


def run_active_probe(
    freqs_hz: Sequence[float],
    duration_per_tone: float = 0.5,
    tx_amp: float = 0.4,
    sample_rate: int = 48000,
    in_device: Optional[int] = None,
    out_device: Optional[int] = None,
) -> list[ToneProbeResult]:
    """Play each stimulus frequency out of Headphone Out while capturing mono Mic response."""
    results: list[ToneProbeResult] = []
    clamped_amp = max(0.01, min(0.9, tx_amp))
    device_pair = _resolve_device_pair(in_device, out_device)

    # Query output channel count safely so mono output devices also work
    out_ch = 2
    try:
        if device_pair[1] is not None:
            info = sd.query_devices(device_pair[1])
            out_ch = min(2, max(1, int(info.get("max_output_channels", 2))))
    except Exception:
        out_ch = 2

    for freq in freqs_hz:
        tx = synthesize_stimulus(freq, duration_per_tone, sample_rate, tx_amp=clamped_amp)
        tx_buf = np.column_stack([tx] * out_ch) if out_ch > 1 else tx.reshape(-1, 1)
        rx = sd.playrec(
            tx_buf,
            samplerate=sample_rate,
            channels=1,
            dtype="float32",
            device=device_pair,
            blocking=True,
        )
        results.append(
            measure_lockin_response(
                rx,
                sample_rate=sample_rate,
                freq_hz=float(freq),
                tx_amp=clamped_amp,
            )
        )
    return results
