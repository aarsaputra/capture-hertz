"""Time-domain decoders for ITU-R M.1677-1 Morse Code (CW) and NEC / Sony SIRC Infrared pulses.

Performance & hardware design notes:
* Boxcar moving-average envelopes use exact O(N) cumulative sums (``_boxcar_mean_1d``)
  and chunked quadrature demodulation so multi-minute 192 kHz WAV recordings
  decode in milliseconds with bounded memory, while global ``dot_unit`` and
  run-length classification prevent slow-CW word splits at chunk boundaries.
* Infrared pulse extraction uses Schmitt-trigger derivative edge reconstruction
  to compensate for exponential RC droop across AC-coupled 3.5 mm audio jacks
  (fc ~ 20-160 Hz) and ranks checksum-verified frames ahead of unverified ones.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np


# ITU-R M.1677-1 International Morse Code table (letters, digits, punctuation)
MORSE_TO_CHAR: dict[str, str] = {
    ".-": "A",
    "-...": "B",
    "-.-.": "C",
    "-..": "D",
    ".": "E",
    "..-.": "F",
    "--.": "G",
    "....": "H",
    "..": "I",
    ".---": "J",
    "-.-": "K",
    ".-..": "L",
    "--": "M",
    "-.": "N",
    "---": "O",
    ".--.": "P",
    "--.-": "Q",
    ".-.": "R",
    "...": "S",
    "-": "T",
    "..-": "U",
    "...-": "V",
    ".--": "W",
    "-..-": "X",
    "-.--": "Y",
    "--..": "Z",
    "-----": "0",
    ".----": "1",
    "..---": "2",
    "...--": "3",
    "....-": "4",
    ".....": "5",
    "-....": "6",
    "--...": "7",
    "---..": "8",
    "----.": "9",
    ".-.-.-": ".",
    "--..--": ",",
    "..--..": "?",
    ".----.": "'",
    "-..-.": "/",
    "-.--.": "(",
    "-.--.-": ")",
    "---...": ":",
    "-.-.-.": ";",
    "-...-": "=",
    ".-.-.": "+",
    "-....-": "-",
    "..--.-": "_",
    ".-..-.": '"',
    ".--.-.": "@",
}


@dataclass
class IRFrame:
    """Decoded infrared remote control frame."""

    protocol: str  # "NEC", "NEC-REPEAT", "SIRC-12", "SIRC-15", "SIRC-20"
    address: int
    command: int
    raw: int
    valid_checksum: bool = True

    def format_short(self) -> str:
        if self.protocol == "NEC-REPEAT":
            return "NEC [REPEAT]"
        if self.protocol == "NEC":
            chk = "" if self.valid_checksum else " (ext/unverified)"
            return f"NEC addr=0x{self.address:02X} cmd=0x{self.command:02X}{chk}"
        return f"{self.protocol} addr=0x{self.address:02X} cmd=0x{self.command:02X}"


def _to_mono_f64(samples: np.ndarray) -> np.ndarray:
    arr = np.asarray(samples, dtype=np.float64)
    if arr.ndim > 1:
        arr = np.mean(arr, axis=1)
    return arr


def _boxcar_mean_1d(arr: np.ndarray, win_len: int) -> np.ndarray:
    """Exact O(N) centered moving average (same length as ``arr``) via cumulative sum."""
    n = arr.size
    if win_len <= 1 or n == 0:
        return arr
    w = min(win_len, n)
    pad_left = w // 2
    pad_right = w - 1 - pad_left
    padded = np.pad(arr, (pad_left, pad_right), mode="constant")
    cs = np.empty(padded.size + 1, dtype=arr.dtype)
    cs[0] = 0
    np.cumsum(padded, out=cs[1:])
    return (cs[w:] - cs[:-w]) / float(w)


def _chunked_quadrature_envelope(
    mono: np.ndarray,
    sample_rate: int,
    carrier_hz: float,
    win_len: int,
    chunk_samples: int = 262144,
) -> np.ndarray:
    """Demodulate amplitude envelope at ``carrier_hz`` in bounded-memory chunks."""
    n = mono.size
    out = np.empty(n, dtype=np.float32)
    overlap = max(win_len * 2, 1024)
    omega = -2.0 * np.pi * carrier_hz / sample_rate

    start = 0
    while start < n:
        end = min(n, start + chunk_samples)
        ext_start = max(0, start - overlap)
        ext_end = min(n, end + overlap)
        seg = mono[ext_start:ext_end]
        idx = np.arange(ext_start, ext_end, dtype=np.float64)
        analytic = seg * np.exp(1j * omega * idx)
        sm_re = _boxcar_mean_1d(analytic.real, win_len)
        sm_im = _boxcar_mean_1d(analytic.imag, win_len)
        env_ext = 2.0 * np.hypot(sm_re, sm_im)
        keep_from = start - ext_start
        keep_to = keep_from + (end - start)
        out[start:end] = env_ext[keep_from:keep_to].astype(np.float32)
        start = end
    return out


def _runs_from_mask(mask: np.ndarray) -> list[tuple[bool, int]]:
    """Convert a boolean array into [(state, length_samples), ...] runs."""
    if mask.size == 0:
        return []
    diffs = np.flatnonzero(np.diff(mask.astype(np.int8)) != 0) + 1
    bounds = np.concatenate(([0], diffs, [mask.size]))
    return [(bool(mask[bounds[i]]), int(bounds[i + 1] - bounds[i])) for i in range(bounds.size - 1)]


def decode_morse_audio(
    samples: np.ndarray,
    sample_rate: int,
    tone_freq: Optional[float] = None,
    min_snr_db: float = 12.0,
) -> tuple[str, float]:
    """Decode CW / Morse code audio into text using subset of ITU-R M.1677-1.

    Returns ``(decoded_text, carrier_hz)``. Returns ``("", 0.0)`` when no clean
    keyed CW tone is present.
    """
    mono = _to_mono_f64(samples)
    if mono.size < max(512, int(0.1 * sample_rate)) or sample_rate <= 0:
        return "", 0.0
    mono = mono - float(np.mean(mono))

    # 1. Identify carrier frequency across up to 3 windows (start, middle, end)
    if tone_freq is None:
        n_fft = min(mono.size, 65536)
        offsets = sorted({0, max(0, (mono.size - n_fft) // 2), max(0, mono.size - n_fft)})
        win = np.hanning(n_fft)
        freqs = np.fft.rfftfreq(n_fft, d=1.0 / sample_rate)
        band = (freqs >= 280.0) & (freqs <= 4000.0)
        if not np.any(band):
            return "", 0.0
        acc_spec = np.zeros( int(np.sum(band)), dtype=np.float64)
        for off in offsets:
            spec = np.abs(np.fft.rfft(mono[off : off + n_fft] * win))
            acc_spec = np.maximum(acc_spec, spec[band])
        best_idx = int(np.argmax(acc_spec))
        carrier = float(freqs[band][best_idx])
        median_mag = float(np.median(acc_spec)) or 1e-12
        peak_mag = float(acc_spec[best_idx])
        if peak_mag <= 0 or 20.0 * np.log10(peak_mag / median_mag) < min_snr_db:
            return "", 0.0
    else:
        carrier = float(tone_freq)

    # 2. Bounded-memory O(N) quadrature envelope demodulation + global run classification
    win_len = max(8, int(round(0.006 * sample_rate)))
    env = _chunked_quadrature_envelope(mono, sample_rate, carrier, win_len=win_len)

    hi = float(np.percentile(env, 95))
    lo = float(np.percentile(env, 15))
    if hi <= 1e-5 or lo > 0.35 * hi:
        return "", 0.0
    if lo > 0 and 20.0 * np.log10(hi / max(lo, 1e-9)) < min_snr_db:
        return "", 0.0

    thresh = lo + 0.42 * (hi - lo)
    on_mask = env >= thresh
    min_glitch = max(1, int(round(0.012 * sample_rate)))

    raw_runs = _runs_from_mask(on_mask)
    cleaned: list[tuple[bool, int]] = []
    for state, length in raw_runs:
        if length < min_glitch and cleaned:
            prev_state, prev_len = cleaned[-1]
            cleaned[-1] = (prev_state, prev_len + length)
        elif cleaned and cleaned[-1][0] == state:
            cleaned[-1] = (state, cleaned[-1][1] + length)
        else:
            cleaned.append((state, length))

    while cleaned and not cleaned[0][0]:
        cleaned.pop(0)
    while cleaned and not cleaned[-1][0]:
        cleaned.pop()

    on_lengths = np.array([length for state, length in cleaned if state], dtype=np.float64)
    if on_lengths.size == 0:
        return "", 0.0

    min_on = float(np.percentile(on_lengths, 15))
    max_on = float(np.percentile(on_lengths, 90))
    if max_on >= 2.1 * min_on:
        split = 0.5 * (min_on + max_on)
        dots = on_lengths[on_lengths < split]
        dot_unit = float(np.median(dots)) if dots.size > 0 else min_on
    else:
        off_lengths = np.array([length for state, length in cleaned if not state], dtype=np.float64)
        short_offs = off_lengths[off_lengths < 1.8 * min_on] if off_lengths.size > 0 else np.array([])
        if short_offs.size > 0 and min_on > 2.2 * float(np.median(short_offs)):
            dot_unit = float(np.median(short_offs))
        else:
            dot_unit = float(np.median(on_lengths))

    dot_sec = dot_unit / sample_rate
    if dot_sec < 0.018 or dot_sec > 0.35:
        return "", 0.0

    dash_cutoff = 2.0 * dot_unit
    char_gap_cutoff = 2.1 * dot_unit
    word_gap_cutoff = 5.2 * dot_unit

    words: list[list[str]] = [[]]
    current_symbols: list[str] = []

    for state, length in cleaned:
        if state:
            current_symbols.append("-" if length >= dash_cutoff else ".")
        else:
            if length >= word_gap_cutoff:
                if current_symbols:
                    ch = MORSE_TO_CHAR.get("".join(current_symbols))
                    if ch:
                        words[-1].append(ch)
                    current_symbols = []
                if words[-1]:
                    words.append([])
            elif length >= char_gap_cutoff:
                if current_symbols:
                    ch = MORSE_TO_CHAR.get("".join(current_symbols))
                    if ch:
                        words[-1].append(ch)
                    current_symbols = []

    if current_symbols:
        ch = MORSE_TO_CHAR.get("".join(current_symbols))
        if ch:
            words[-1].append(ch)

    decoded_words = ["".join(w) for w in words if w]
    text = " ".join(decoded_words)
    return (text, round(carrier, 1)) if text else ("", 0.0)


def _extract_ir_waveforms(mono: np.ndarray, sample_rate: int) -> list[np.ndarray]:
    """Return candidate 1D pulse waveforms (positive-going marks) for one window."""
    candidates: list[np.ndarray] = []
    centered = mono - float(np.median(mono))
    peak = float(np.max(np.abs(centered)))
    if peak <= 1e-4:
        return candidates

    # If sampled at >= 80 kHz, check whether a ~36-40 kHz IR carrier is present
    if sample_rate >= 80000 and mono.size >= 2048:
        n_fft = min(mono.size, 65536)
        spec = np.abs(np.fft.rfft(centered[:n_fft]))
        freqs = np.fft.rfftfreq(n_fft, d=1.0 / sample_rate)
        hf_mask = (freqs >= 30000.0) & (freqs <= min(46000.0, sample_rate * 0.49))
        lf_mask = (freqs >= 100.0) & (freqs <= 5000.0)
        if np.any(hf_mask) and np.max(spec[hf_mask]) > 0.6 * max(float(np.max(spec[lf_mask])), 1e-9):
            carrier_hz = float(freqs[hf_mask][int(np.argmax(spec[hf_mask]))])
            win = max(4, int(round(0.0002 * sample_rate)))
            demod = _chunked_quadrature_envelope(centered, sample_rate, carrier_hz, win_len=win).astype(
                np.float64
            )
            candidates.append(demod)

    candidates.append(centered)
    candidates.append(-centered)
    return candidates


def _reconstruct_runs_from_edges(wave: np.ndarray, sample_rate: int) -> list[tuple[bool, float]]:
    """Reconstruct rectangular IR pulse runs from rising/falling derivative spikes."""
    smooth_n = max(1, int(round(0.00008 * sample_rate)))
    sm = _boxcar_mean_1d(wave, smooth_n) if smooth_n > 1 else wave
    dv = np.diff(sm, prepend=sm[0])

    abs_dv = np.abs(dv)
    peak_dv = float(np.percentile(abs_dv, 99.9))
    med_dv = float(np.median(abs_dv)) or 1e-12
    if peak_dv <= 1e-6 or peak_dv < 8.0 * med_dv:
        return []

    th = 0.25 * peak_dv
    max_mark = int(0.015 * sample_rate)
    min_mark = max(1, int(round(0.00018 * sample_rate)))

    pos_idx = dv > th
    neg_idx = dv < -th
    events = np.flatnonzero(pos_idx | neg_idx)
    if events.size == 0 or events.size > 20000:
        return []

    mask = np.zeros(wave.size, dtype=bool)
    state = False
    since = 0
    last_i = 0

    for idx in events:
        i_val = int(idx)
        if state:
            if i_val - since > max_mark:
                mask[last_i : since + max_mark] = True
                state = False
            else:
                mask[last_i:i_val] = True
        if pos_idx[i_val] and not state:
            state = True
            since = i_val
        elif neg_idx[i_val] and state and (i_val - since) >= min_mark:
            state = False
        last_i = i_val

    return [(s, (length / sample_rate) * 1_000_000.0) for s, length in _runs_from_mask(mask)]


def _parse_runs_for_ir(runs_us: list[tuple[bool, float]]) -> list[IRFrame]:
    """Parse [(is_mark, duration_microseconds), ...] into NEC and Sony SIRC frames."""
    frames: list[IRFrame] = []
    n = len(runs_us)
    i = 0
    while i < n:
        is_mark, dur_us = runs_us[i]
        if not is_mark:
            i += 1
            continue

        # 1. NEC leader mark (~9000 us: accept 6000..12000 us; scale unit to remote clock drift)
        if 6000.0 <= dur_us <= 12000.0 and i + 1 < n and not runs_us[i + 1][0]:
            scale = dur_us / 9000.0
            space_us = runs_us[i + 1][1]
            if (1650.0 * scale) <= space_us <= (2950.0 * scale) and i + 2 < n and runs_us[i + 2][0]:
                if (220.0 * scale) <= runs_us[i + 2][1] <= (1050.0 * scale):
                    frames.append(IRFrame(protocol="NEC-REPEAT", address=0, command=0, raw=0))
                    i += 3
                    continue
            if (3200.0 * scale) <= space_us <= (5900.0 * scale) and i + 66 <= n:
                bits: list[int] = []
                ok = True
                idx = i + 2
                for _ in range(32):
                    m_state, m_us = runs_us[idx]
                    s_state, s_us = runs_us[idx + 1]
                    if not m_state or s_state or not ((180.0 * scale) <= m_us <= (1020.0 * scale)):
                        ok = False
                        break
                    if (180.0 * scale) <= s_us <= (1050.0 * scale):
                        bits.append(0)
                    elif (1060.0 * scale) <= s_us <= (2500.0 * scale):
                        bits.append(1)
                    else:
                        ok = False
                        break
                    idx += 2
                if ok and len(bits) == 32:
                    raw_val = sum(bit << b_idx for b_idx, bit in enumerate(bits))
                    addr = raw_val & 0xFF
                    addr_inv = (raw_val >> 8) & 0xFF
                    cmd = (raw_val >> 16) & 0xFF
                    cmd_inv = (raw_val >> 24) & 0xFF
                    std_chk = ((addr ^ addr_inv) == 0xFF) and ((cmd ^ cmd_inv) == 0xFF)
                    eff_addr = addr if ((addr ^ addr_inv) == 0xFF) else (raw_val & 0xFFFF)
                    frames.append(
                        IRFrame(
                            protocol="NEC",
                            address=eff_addr,
                            command=cmd,
                            raw=raw_val,
                            valid_checksum=std_chk,
                        )
                    )
                    i = idx + 1
                    continue

        # 2. Sony SIRC leader mark (~2400 us: accept 1800..3100 us; scale unit to leader)
        if 1800.0 <= dur_us <= 3100.0 and i + 1 < n and not runs_us[i + 1][0]:
            scale = dur_us / 2400.0
            if (260.0 * scale) <= runs_us[i + 1][1] <= (1050.0 * scale):
                bits = []
                idx = i + 2
                while idx < n and len(bits) < 20:
                    m_state, m_us = runs_us[idx]
                    if not m_state:
                        break
                    if (300.0 * scale) <= m_us <= (910.0 * scale):
                        bits.append(0)
                    elif (920.0 * scale) <= m_us <= (1720.0 * scale):
                        bits.append(1)
                    else:
                        break
                    if idx + 1 < n and not runs_us[idx + 1][0]:
                        if runs_us[idx + 1][1] > (2500.0 * scale):
                            idx += 1
                            break
                        idx += 2
                    else:
                        idx += 1
                        break

                if len(bits) in (12, 15, 20):
                    raw_val = sum(bit << b_idx for b_idx, bit in enumerate(bits))
                    cmd = raw_val & 0x7F
                    addr = raw_val >> 7
                    frames.append(
                        IRFrame(
                            protocol=f"SIRC-{len(bits)}",
                            address=addr,
                            command=cmd,
                            raw=raw_val,
                        )
                    )
                    i = idx
                    continue

        i += 1
    return frames


def _decode_ir_window(window_mono: np.ndarray, sample_rate: int) -> list[IRFrame]:
    """Decode IR frames from a single bounded window, preferring checksum-valid candidates."""
    waveforms = _extract_ir_waveforms(window_mono, sample_rate)
    best_frames: list[IRFrame] = []
    best_score = -1

    def evaluate(runs_us: list[tuple[bool, float]]) -> None:
        nonlocal best_frames, best_score
        if not runs_us:
            return
        parsed = _parse_runs_for_ir(runs_us)
        if not parsed:
            return
        # Score: checksum-verified NEC = 3 pts, SIRC/REPEAT = 2 pts, unverified NEC = 1 pt
        score = sum(
            3 if (f.protocol == "NEC" and f.valid_checksum) else (1 if f.protocol == "NEC" else 2)
            for f in parsed
        )
        if score > best_score:
            best_score = score
            best_frames = parsed

    for wave in waveforms:
        evaluate(_reconstruct_runs_from_edges(wave, sample_rate))

    if best_score >= 2:
        return best_frames

    min_glitch_samples = max(1, int(round(0.00012 * sample_rate)))
    for wave in waveforms:
        hi = float(np.percentile(wave, 99.5))
        lo = float(np.median(wave))
        if hi - lo <= 1e-4:
            continue
        mask = wave >= (lo + 0.40 * (hi - lo))
        raw_runs = _runs_from_mask(mask)
        cleaned: list[tuple[bool, int]] = []
        for state, length in raw_runs:
            if length < min_glitch_samples and cleaned:
                p_state, p_len = cleaned[-1]
                cleaned[-1] = (p_state, p_len + length)
            elif cleaned and cleaned[-1][0] == state:
                cleaned[-1] = (state, cleaned[-1][1] + length)
            else:
                cleaned.append((state, length))
        evaluate([(state, (length / sample_rate) * 1_000_000.0) for state, length in cleaned])

    return best_frames


def decode_ir_pulses(samples: np.ndarray, sample_rate: int) -> list[IRFrame]:
    """Decode NEC and Sony SIRC infrared remote frames in bounded-memory 4s windows."""
    mono = _to_mono_f64(samples)
    if mono.size < 256 or sample_rate < 8000:
        return []

    win_samples = int(4.0 * sample_rate)
    if mono.size <= win_samples:
        return _decode_ir_window(mono, sample_rate)

    overlap = int(0.15 * sample_rate)  # > 108 ms max NEC frame length
    step = max(1, win_samples - overlap)
    all_frames: list[IRFrame] = []
    start = 0
    while start < mono.size:
        seg = mono[start : start + win_samples]
        # Fast energy pre-gate on window
        if float(np.max(np.abs(seg - np.median(seg)))) > 1e-4:
            for frame in _decode_ir_window(seg, sample_rate):
                # Avoid duplicate frame decoded across the 150ms overlap seam
                if not all_frames or (
                    frame.protocol != all_frames[-1].protocol or frame.raw != all_frames[-1].raw
                ):
                    all_frames.append(frame)
        if start + win_samples >= mono.size:
            break
        start += step
    return all_frames
