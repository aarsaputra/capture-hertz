"""Offline WAV file signal analyzer (FFT categories, DTMF, CTCSS with persistence, Morse CW & IR)."""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
import math
from pathlib import Path
from typing import Optional

import numpy as np
from scipy.io import wavfile

from capture_hertz.analyzer import analyze_block
from capture_hertz.decoders import IRFrame, decode_ir_pulses, decode_morse_audio
from capture_hertz.logger import CaptureLogger


@dataclass
class WavAnalysisReport:
    """Complete frequency-domain and time-domain analysis summary of a WAV file."""

    path: str
    sample_rate: int
    channels: int
    duration_sec: float
    total_blocks: int
    mains_freq: int
    dbfs_min: float
    dbfs_avg: float
    dbfs_max: float
    peak_max: float
    hum_hits: int
    hum_rate_pct: float
    hum_max_db: float
    categories: dict[str, int]
    top_dominant_freqs_hz: list[tuple[int, int]]
    dtmf_sequence: str
    ctcss_tones: list[tuple[float, int]]
    morse_text: str
    morse_carrier_hz: float
    ir_frames: list[IRFrame]


def _normalize_pcm(data: np.ndarray) -> tuple[np.ndarray, int]:
    """Normalize scipy.io.wavfile array to mono float32 in [-1.0, 1.0].

    Note: SciPy returns 24-bit PCM WAVs as left-justified (MSB-aligned) int32,
    so dividing int32 by 2^31 correctly scales both 24-bit and 32-bit PCM.
    """
    channels = 1 if data.ndim == 1 else int(data.shape[1])
    if np.issubdtype(data.dtype, np.floating):
        arr = data.astype(np.float32)
    elif data.dtype == np.uint8:
        arr = (data.astype(np.float32) - 128.0) / 128.0
    elif data.dtype == np.int16:
        arr = data.astype(np.float32) / 32768.0
    elif data.dtype == np.int32:
        arr = data.astype(np.float32) / 2147483648.0
    else:
        max_val = float(np.max(np.abs(data))) or 1.0
        arr = data.astype(np.float32) / max_val

    if arr.ndim > 1:
        arr = np.mean(arr, axis=1).astype(np.float32)
    return arr, channels


def analyze_wav_file(
    wav_path: Path | str,
    block_size: int = 4096,
    mains_freq: int = 50,
    hum_threshold_db: float = -55.0,
    lf_window_sec: float = 1.0,
    lang: str = "en",
    log_path: Optional[Path | str] = None,
) -> WavAnalysisReport:
    """Analyze a WAV recording across frequency-domain blocks and time-domain decoders."""
    path = Path(wav_path)
    sr, raw = wavfile.read(str(path))
    sr = int(sr)
    mono, channels = _normalize_pcm(raw)
    duration_sec = round(mono.size / sr, 3) if sr > 0 else 0.0

    lf_blocks = max(1, math.ceil(lf_window_sec * sr / block_size))
    history: deque[np.ndarray] = deque(maxlen=lf_blocks)

    dbfs_vals: list[float] = []
    peak_vals: list[float] = []
    hum_hits = 0
    hum_dbs: list[float] = []
    categories: Counter[str] = Counter()
    freq_counts: Counter[int] = Counter()
    dtmf_chars: list[str] = []
    ctcss_counts: Counter[float] = Counter()

    # Persistence tracker for CTCSS across consecutive LF windows
    ctcss_last: Optional[float] = None
    ctcss_streak = 0

    logger_ctx = CaptureLogger(log_path, sample_rate=sr, device_name=path.name) if log_path is not None else None
    if logger_ctx is not None:
        logger_ctx.__enter__()
    try:
        total_samples = mono.size
        offset = 0
        while offset < total_samples:
            chunk = mono[offset : offset + block_size]
            offset += block_size
            # Avoid pushing zero-padded partial trailing blocks into the LF history
            if chunk.size < block_size:
                if dbfs_vals:
                    break
                if chunk.size < 64:
                    break

            history.append(chunk)
            metrics = analyze_block(
                chunk,
                sample_rate=sr,
                hum_threshold_db=hum_threshold_db,
                mains_freq=mains_freq,
                lang=lang,
                lf_samples=np.concatenate(history),
            )
            if logger_ctx is not None:
                logger_ctx.write(metrics)

            dbfs_vals.append(metrics.dbfs)
            peak_vals.append(metrics.peak)
            if metrics.hum_50hz_detected:
                hum_hits += 1
            hum_dbs.append(metrics.hum_50hz_db)
            categories[metrics.interpretation.category] += 1
            freq_counts[round(metrics.dominant_freq)] += 1

            ch = metrics.interpretation.dtmf_char
            if ch and (not dtmf_chars or dtmf_chars[-1] != ch):
                dtmf_chars.append(ch)

            hz = metrics.interpretation.ctcss_hz
            if hz is not None:
                if hz == ctcss_last:
                    ctcss_streak += 1
                else:
                    ctcss_last = hz
                    ctcss_streak = 1
                if ctcss_streak >= 2 or len(dbfs_vals) <= lf_blocks + 1:
                    ctcss_counts[hz] += 1
            else:
                ctcss_last = None
                ctcss_streak = 0
    finally:
        if logger_ctx is not None:
            logger_ctx.__exit__(None, None, None)

    morse_text, morse_carrier = decode_morse_audio(mono, sr)
    ir_frames = decode_ir_pulses(mono, sr)

    n_blocks = len(dbfs_vals)
    return WavAnalysisReport(
        path=str(path),
        sample_rate=sr,
        channels=channels,
        duration_sec=duration_sec,
        total_blocks=n_blocks,
        mains_freq=mains_freq,
        dbfs_min=round(min(dbfs_vals), 2) if n_blocks else -100.0,
        dbfs_avg=round(sum(dbfs_vals) / n_blocks, 2) if n_blocks else -100.0,
        dbfs_max=round(max(dbfs_vals), 2) if n_blocks else -100.0,
        peak_max=round(max(peak_vals), 6) if n_blocks else 0.0,
        hum_hits=hum_hits,
        hum_rate_pct=round((hum_hits / n_blocks) * 100.0, 1) if n_blocks else 0.0,
        hum_max_db=round(max(hum_dbs), 2) if n_blocks else -100.0,
        categories=dict(categories.most_common()),
        top_dominant_freqs_hz=freq_counts.most_common(5),
        dtmf_sequence="".join(dtmf_chars),
        ctcss_tones=ctcss_counts.most_common(5),
        morse_text=morse_text,
        morse_carrier_hz=morse_carrier,
        ir_frames=ir_frames,
    )
