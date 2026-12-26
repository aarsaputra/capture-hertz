"""Quick WAV recording helper for signal analysis in external tools (e.g. Audacity)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np
from scipy.io import wavfile
import sounddevice as sd


def default_recording_path(output_dir: Path | str = "recordings") -> Path:
    """Generate a timestamped WAV file path inside output_dir."""
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return directory / f"capture_{stamp}.wav"


def record_wav(
    output_path: Path | str,
    duration_sec: float = 5.0,
    sample_rate: int = 48000,
    device: Optional[int] = None,
    channels: int = 1,
) -> Path:
    """Record audio from the specified input device and save as 16-bit PCM WAV."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    frames = max(1, int(round(duration_sec * sample_rate)))
    recording = sd.rec(
        frames,
        samplerate=sample_rate,
        channels=channels,
        dtype="float32",
        device=device,
    )
    sd.wait()

    clipped = np.clip(recording, -1.0, 1.0)
    pcm16 = (clipped * 32767.0).astype(np.int16)
    if channels == 1 and pcm16.ndim > 1:
        pcm16 = pcm16[:, 0]

    wavfile.write(str(path), sample_rate, pcm16)
    return path
