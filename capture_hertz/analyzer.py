"""Real-time DSP, dual-window FFT analysis, and bilingual signal interpretation.

Two analysis windows are used:

* The short block (default 4096 samples = 85.3 ms at 48 kHz, bin spacing
  11.72 Hz, Hann -3 dB width ~16.9 Hz / null-to-null 46.9 Hz, zero-padded to
  32768 points = 1.46 Hz bin spacing) drives the level meter, DTMF decoding,
  differential baseline EMI (>= 300 Hz), and peaks above ``LF_SPLIT_HZ``.
* A longer rolling low-frequency (LF) window (default ~1.0 s, Hann -3 dB width
  ~1.4 Hz, zero-padded to 262144 points = 0.183 Hz bin spacing) drives 50/60 Hz
  mains hum, harmonics, CTCSS (using 3-bin log-dB parabolic interpolation on
  the unpadded LF transform + vocal harmonic-family rejection), and peaks below
  ``LF_SPLIT_HZ``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np
from scipy.signal import find_peaks

from capture_hertz.i18n import t


LF_SPLIT_HZ = 300.0
MIN_CTCSS_WINDOW_SEC = 0.95
DB_FLOOR = -100.0

SPECTRUM_BANDS: tuple[tuple[str, float, float], ...] = (
    ("20-60 Hz", 20.0, 60.0),
    ("60-120 Hz", 60.0, 120.0),
    ("120-250 Hz", 120.0, 250.0),
    ("250-500 Hz", 250.0, 500.0),
    ("500-1k Hz", 500.0, 1000.0),
    ("1k-2k Hz", 1000.0, 2000.0),
    ("2k-5k Hz", 2000.0, 5000.0),
    ("5k-10k Hz", 5000.0, 10000.0),
    ("10k-20k Hz", 10000.0, 20000.0),
)

DTMF_LOW_FREQS = (697.0, 770.0, 852.0, 941.0)
DTMF_HIGH_FREQS = (1209.0, 1336.0, 1477.0, 1633.0)
DTMF_KEYPAD: tuple[tuple[str, ...], ...] = (
    ("1", "2", "3", "A"),
    ("4", "5", "6", "B"),
    ("7", "8", "9", "C"),
    ("*", "0", "#", "D"),
)

# 39 commonly used CTCSS tones (Hz): the 38-tone EIA/TIA-603 set plus 254.1 Hz.
CTCSS_TONES: tuple[float, ...] = (
    67.0, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8,
    97.4, 100.0, 103.5, 107.2, 110.9, 114.8, 118.8, 123.0, 127.3, 131.8,
    136.5, 141.3, 146.2, 151.4, 156.7, 162.2, 167.9, 173.8, 179.9, 186.2,
    192.8, 203.5, 210.7, 218.1, 225.7, 233.6, 241.8, 250.3, 254.1,
)


@dataclass
class SignalInterpretation:
    """Human-readable translation of the dominant captured signal."""

    category: str  # "IDLE", "PLN_HUM", "EMI_LEAKAGE", "DTMF_SIGNAL", "CTCSS_TONE", "AUDIO_TONE"
    label: str
    detail: str
    confidence: str
    dtmf_char: Optional[str] = None
    ctcss_hz: Optional[float] = None


@dataclass
class BaselineProfile:
    """Ambient background spectrum profile used for differential EMI detection."""

    sample_rate: int
    freqs: np.ndarray
    short_db: np.ndarray
    mains_hum_db: float = DB_FLOOR


@dataclass
class SignalMetrics:
    """Computed time-domain and frequency-domain metrics for one audio block."""

    rms: float
    dbfs: float
    peak: float
    dominant_freq: float
    top_peaks: list[tuple[float, float]]
    hum_50hz_detected: bool  # name kept for log compatibility; tracks mains_freq (50 or 60 Hz)
    hum_50hz_db: float
    harmonics_db: dict[int, float]
    spectrum_bands: list[tuple[str, float]]
    interpretation: SignalInterpretation
    mains_freq: int = 50
    lf_window_sec: float = 0.0
    baseline_delta: Optional[tuple[float, float, float]] = None  # (freq_hz, current_db, delta_db)


@dataclass
class SessionStats:
    """Running counters for live monitoring session notes on the dashboard."""

    total_blocks: int = 0
    category_counts: dict[str, int] = field(
        default_factory=lambda: {
            "PLN_HUM": 0,
            "EMI_LEAKAGE": 0,
            "DTMF_SIGNAL": 0,
            "CTCSS_TONE": 0,
            "AUDIO_TONE": 0,
            "IDLE": 0,
        }
    )
    max_dbfs: float = DB_FLOOR
    dtmf_history: list[str] = field(default_factory=list)
    dropped_blocks: int = 0
    baseline_anomalies: int = 0
    morse_text: str = ""
    ir_history: list[str] = field(default_factory=list)

    def update(self, metrics: SignalMetrics) -> None:
        """Update running counters from a newly analyzed SignalMetrics block."""
        self.total_blocks += 1
        cat = metrics.interpretation.category
        self.category_counts[cat] = self.category_counts.get(cat, 0) + 1
        if metrics.dbfs > self.max_dbfs:
            self.max_dbfs = metrics.dbfs
        if metrics.baseline_delta is not None:
            self.baseline_anomalies += 1
        ch = metrics.interpretation.dtmf_char
        if ch and (not self.dtmf_history or self.dtmf_history[-1] != ch):
            self.dtmf_history.append(ch)
            if len(self.dtmf_history) > 16:
                self.dtmf_history = self.dtmf_history[-16:]


@dataclass
class _Spectrum:
    freqs: np.ndarray
    db: np.ndarray
    bin_hz: float
    window_sec: float


def _to_mono(samples: np.ndarray) -> np.ndarray:
    arr = np.asarray(samples, dtype=np.float64)
    if arr.ndim > 1:
        arr = np.mean(arr, axis=1)
    if arr.size == 0:
        return arr
    return arr - float(np.mean(arr))


def _mag_to_db(mag: float, floor_db: float = DB_FLOOR) -> float:
    if mag <= 0.0:
        return floor_db
    return max(floor_db, 20.0 * float(np.log10(mag)))


def _spectrum(mono: np.ndarray, sample_rate: int, min_fft: Optional[int] = None) -> _Spectrum:
    """Hann-windowed amplitude spectrum in dBFS (unit sine ~ 0 dBFS).

    When ``min_fft`` is None, computes the unpadded N-point transform (ideal for
    bias-free parabolic peak interpolation).
    """
    n = mono.size
    window = np.hanning(n)
    win_sum = float(np.sum(window)) or 1.0
    n_fft = n if min_fft is None else (1 << int(np.ceil(np.log2(max(n, min_fft)))))
    mags = (2.0 / win_sum) * np.abs(np.fft.rfft(mono * window, n=n_fft))
    db = 20.0 * np.log10(np.maximum(mags, 10 ** (DB_FLOOR / 20.0)))
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sample_rate)
    return _Spectrum(freqs=freqs, db=db, bin_hz=sample_rate / n_fft, window_sec=n / sample_rate)


def _band_max(spec: _Spectrum, f_low: float, f_high: float) -> tuple[float, float]:
    """Return (frequency, dB) of the strongest bin in [f_low, f_high]."""
    mask = (spec.freqs >= f_low) & (spec.freqs <= f_high)
    if not np.any(mask):
        return 0.0, DB_FLOOR
    idx = int(np.argmax(spec.db[mask]))
    return float(spec.freqs[mask][idx]), float(spec.db[mask][idx])


def _peaks_in_band(
    spec: _Spectrum, f_low: float, f_high: float, min_spacing_hz: float, limit: int
) -> list[tuple[float, float]]:
    mask = (spec.freqs >= f_low) & (spec.freqs < f_high)
    if not np.any(mask):
        return []
    freqs = spec.freqs[mask]
    db = spec.db[mask]
    distance = max(1, int(round(min_spacing_hz / max(spec.bin_hz, 1e-9))))
    idx, _ = find_peaks(db, distance=distance)
    if idx.size == 0:
        idx = np.array([int(np.argmax(db))])
    ranked = sorted(idx, key=lambda i: db[i], reverse=True)
    sidelobe_hz = 12.0 / max(spec.window_sec, 1e-6)
    kept: list[int] = []
    for i in ranked:
        if any(abs(freqs[i] - freqs[k]) <= sidelobe_hz and db[k] - db[i] >= 25.0 for k in kept):
            continue
        kept.append(i)
        if len(kept) >= limit:
            break
    return [(float(freqs[i]), float(db[i])) for i in kept]


def decode_dtmf(
    top_peaks: list[tuple[float, float]],
    noise_floor_db: float,
    tolerance_hz: float = 20.0,
    min_db: float = -55.0,
    max_twist_db: float = 10.0,
) -> Optional[str]:
    """Decode a DTMF keypad digit if matching low & high tone pairs pass ITU-T Q.24 twist."""
    strong_peaks = [
        (f, db)
        for f, db in top_peaks
        if db >= min_db and (db - noise_floor_db) >= 14.0
    ]
    if len(strong_peaks) < 2:
        return None

    best_low: Optional[tuple[int, float, float]] = None
    best_high: Optional[tuple[int, float, float]] = None

    for freq, db in strong_peaks:
        for r_idx, target_low in enumerate(DTMF_LOW_FREQS):
            if abs(freq - target_low) <= tolerance_hz:
                if best_low is None or db > best_low[1]:
                    best_low = (r_idx, db, freq)
        for c_idx, target_high in enumerate(DTMF_HIGH_FREQS):
            if abs(freq - target_high) <= tolerance_hz:
                if best_high is None or db > best_high[1]:
                    best_high = (c_idx, db, freq)

    if best_low is None or best_high is None:
        return None
    # Q.24 twist check: low and high tones must be within max_twist_db of each other
    if abs(best_low[1] - best_high[1]) > max_twist_db:
        return None
    # Reject 2nd harmonic of low tone masquerading as a high tone (e.g. 2 * 697 = 1394, 2 * 770 = 1540)
    if abs(best_high[2] - 2.0 * best_low[2]) <= tolerance_hz and (best_low[1] - best_high[1]) >= 6.0:
        return None
    return DTMF_KEYPAD[best_low[0]][best_high[0]]


def _is_mains_harmonic(freq: float, mains_freq: int = 50, tolerance_hz: float = 4.0) -> bool:
    if freq < (mains_freq - 5.0) or freq > (mains_freq * 7 + 5.0):
        return False
    nearest = round(freq / mains_freq) * mains_freq
    return abs(freq - nearest) <= tolerance_hz


def _parabolic_peak_interp(spec: _Spectrum, idx: int) -> tuple[float, float]:
    """3-bin parabolic vertex interpolation on log-magnitude (dB) spectrum."""
    if idx <= 0 or idx + 1 >= spec.db.size:
        return float(spec.freqs[idx]), float(spec.db[idx])
    y_m1 = float(spec.db[idx - 1])
    y_0 = float(spec.db[idx])
    y_p1 = float(spec.db[idx + 1])
    denom = y_m1 - 2.0 * y_0 + y_p1
    if abs(denom) < 1e-12:
        return float(spec.freqs[idx]), y_0
    delta = 0.5 * (y_m1 - y_p1) / denom
    delta = max(-0.75, min(0.75, delta))
    interp_freq = float(spec.freqs[idx]) + delta * spec.bin_hz
    interp_db = y_0 - 0.25 * (y_m1 - y_p1) * delta
    return interp_freq, interp_db


def _has_vocal_harmonic_family(
    unpadded: _Spectrum,
    f0_hz: float,
    f0_db: float,
    mains_freq: int,
    hum_present: bool,
) -> bool:
    """Return True if both 2*f0 and 3*f0 appear as prominent harmonic peaks (typical of human voice)."""
    hits = 0
    for mult in (2, 3):
        hf = mult * f0_hz
        if hf + 25.0 >= unpadded.freqs[-1]:
            return False
        if hum_present and _is_mains_harmonic(hf, mains_freq=mains_freq, tolerance_hz=2.5):
            return False
        _, peak_db = _band_max(unpadded, hf - 2.0, hf + 2.0)
        surr_mask = (np.abs(unpadded.freqs - hf) >= 5.0) & (np.abs(unpadded.freqs - hf) <= 30.0)
        if not np.any(surr_mask):
            return False
        local_floor = float(np.median(unpadded.db[surr_mask]))
        if (peak_db - local_floor) >= 10.0 and (f0_db - peak_db) <= 18.0:
            hits += 1
    return hits >= 2


def decode_ctcss(
    lf_unpadded: _Spectrum,
    mains_freq: int,
    hum_db: float,
    hum_threshold_db: float,
    tolerance_hz: float = 0.5,
    min_db: float = -52.0,
    min_prominence_db: float = 18.0,
) -> Optional[tuple[float, float]]:
    """Detect a CTCSS sub-audible tone from the unpadded LF (>= ~1.0s) spectrum.

    * Uses 3-bin log-dB parabolic interpolation on the unpadded FFT (avoiding
      zero-padding grid bias) with a tight +-0.5 Hz tolerance.
    * Does NOT gate against global voice-band peaks (300-3000 Hz), so CTCSS
      continues decoding during radio speech!
    * Rejects male/female vocal F0 fundamentals (85-250 Hz) via a 2f+3f
      harmonic-family check.
    """
    if lf_unpadded.window_sec < MIN_CTCSS_WINDOW_SEC:
        return None

    sub_mask = (lf_unpadded.freqs >= 64.0) & (lf_unpadded.freqs <= 260.0)
    if not np.any(sub_mask):
        return None
    sub_indices = np.flatnonzero(sub_mask)
    sub_db = lf_unpadded.db[sub_indices]
    sub_floor_db = float(np.median(sub_db))

    # Reference level in sub-audible band excluding mains harmonics
    non_mains_dbs = [
        float(lf_unpadded.db[i])
        for i in sub_indices
        if not _is_mains_harmonic(float(lf_unpadded.freqs[i]), mains_freq=mains_freq, tolerance_hz=2.5)
    ]
    sub_non_mains_max = max(non_mains_dbs) if non_mains_dbs else DB_FLOOR

    min_dist = max(1, int(round(4.0 / max(lf_unpadded.bin_hz, 1e-6))))
    rel_peaks, _ = find_peaks(sub_db, distance=min_dist)
    if rel_peaks.size == 0:
        rel_peaks = np.array([int(np.argmax(sub_db))])
    ranked_rel = sorted(rel_peaks, key=lambda r: sub_db[r], reverse=True)[:3]

    fundamental_present = hum_db >= hum_threshold_db
    matched: list[tuple[float, float]] = []

    for r in ranked_rel:
        abs_idx = int(sub_indices[r])
        interp_f, interp_db = _parabolic_peak_interp(lf_unpadded, abs_idx)
        if interp_db < min_db or (interp_db - sub_floor_db) < min_prominence_db:
            continue

        harmonic = round(interp_f / mains_freq)
        on_mains_harm = harmonic >= 1 and abs(interp_f - harmonic * mains_freq) <= 1.5
        if on_mains_harm and fundamental_present and hum_db >= interp_db - 20.0:
            continue

        # Must be within 8 dB of the strongest non-mains component in the sub-audible band
        if sub_non_mains_max > DB_FLOOR and (sub_non_mains_max - interp_db) > 8.0:
            continue

        nearest = min(CTCSS_TONES, key=lambda tone: abs(tone - interp_f))
        if abs(nearest - interp_f) > tolerance_hz:
            continue

        if _has_vocal_harmonic_family(lf_unpadded, interp_f, interp_db, mains_freq, fundamental_present):
            continue

        matched.append((nearest, interp_db))

    return matched[0] if len(matched) == 1 else None


def interpret_signal(
    dbfs: float,
    dominant_freq: float,
    top_peaks: list[tuple[float, float]],
    hum_detected: bool,
    hum_db: float,
    harmonics_db: dict[int, float],
    median_floor_db: float,
    mains_freq: int = 50,
    lang: str = "en",
    dtmf_peaks: Optional[list[tuple[float, float]]] = None,
    ctcss_match: Optional[tuple[float, float]] = None,
    other_mains_db: float = DB_FLOOR,
) -> SignalInterpretation:
    """Translate raw FFT & RMS metrics into one of the target signal categories."""
    top_db = top_peaks[0][1] if top_peaks else DB_FLOOR
    conf_high = t("conf_high", lang)
    conf_med = t("conf_med", lang)
    conf_low = t("conf_low", lang)

    # 1. Idle / background silence
    if dbfs < -70.0 and not hum_detected and top_db < -65.0:
        return SignalInterpretation(
            category="IDLE",
            label=t("interp_idle_label", lang),
            detail=t("interp_idle_detail", lang),
            confidence=conf_high,
        )

    # 2. Cable-to-cable DTMF data signal
    dtmf_char = decode_dtmf(dtmf_peaks if dtmf_peaks is not None else top_peaks, noise_floor_db=median_floor_db)
    if dtmf_char is not None:
        return SignalInterpretation(
            category="DTMF_SIGNAL",
            label=t("interp_dtmf_label", lang),
            detail=t("interp_dtmf_detail", lang, ch=dtmf_char),
            confidence=conf_high,
            dtmf_char=dtmf_char,
        )

    # 3. CTCSS sub-audible radio tone (permitted even alongside stronger >=300 Hz voice!)
    if ctcss_match is not None and (not hum_detected or ctcss_match[1] >= hum_db):
        tone_hz, tone_db = ctcss_match
        return SignalInterpretation(
            category="CTCSS_TONE",
            label=t("interp_ctcss_label", lang),
            detail=t("interp_ctcss_detail", lang, hz=tone_hz, db=tone_db),
            confidence=conf_high,
            ctcss_hz=tone_hz,
        )

    # 4. 50/60 Hz AC electric field / mains hum & harmonics
    if hum_detected and (
        _is_mains_harmonic(dominant_freq, mains_freq=mains_freq)
        or (top_db - hum_db) <= 8.0
    ):
        harmonic_hits = [
            f"{hz} Hz" for hz, h_db in sorted(harmonics_db.items()) if h_db >= -55.0
        ]
        harm_note = (
            f" + {'harmonics' if lang == 'en' else 'harmonik'} ({', '.join(harmonic_hits)})"
            if harmonic_hits
            else ""
        )
        return SignalInterpretation(
            category="PLN_HUM",
            label=t("interp_hum_label", lang, mains=mains_freq),
            detail=t("interp_hum_detail", lang, mains=mains_freq, db=hum_db, harm=harm_note),
            confidence=conf_high if hum_db >= -32.0 else conf_med,
        )

    # 5. Cable-to-cable single audio / Morse / CW tone
    if top_peaks and dominant_freq >= 180.0 and not _is_mains_harmonic(dominant_freq, mains_freq=mains_freq):
        prominence = top_db - median_floor_db
        second_db = top_peaks[1][1] if len(top_peaks) > 1 else DB_FLOOR
        if prominence >= 20.0 and (top_db - second_db) >= 12.0:
            return SignalInterpretation(
                category="AUDIO_TONE",
                label=t("interp_tone_label", lang),
                detail=t("interp_tone_detail", lang, freq=dominant_freq, db=top_db),
                confidence=conf_high,
            )

    # 6. Electromagnetic interference (EMI) leakage from electronics (20 Hz - 24 kHz)
    alt_mains = 60 if mains_freq == 50 else 50
    if not hum_detected and abs(dominant_freq - alt_mains) <= 2.5 and other_mains_db >= -50.0:
        emi_hint = (
            f"strong {alt_mains} Hz mains detected — pass `--mains-freq {alt_mains}` if on a {alt_mains} Hz grid."
            if lang == "en"
            else f"terdeteksi listrik {alt_mains} Hz kuat — gunakan `--mains-freq {alt_mains}` jika berada di jaringan {alt_mains} Hz."
        )
    elif dominant_freq >= 1000.0:
        emi_hint = t("emi_hint_high", lang)
    elif dominant_freq >= 120.0:
        emi_hint = t("emi_hint_mid", lang)
    else:
        emi_hint = t("emi_hint_low", lang)

    return SignalInterpretation(
        category="EMI_LEAKAGE",
        label=t("interp_emi_label", lang),
        detail=t("interp_emi_detail", lang, freq=dominant_freq, db=top_db, hint=emi_hint),
        confidence=conf_med if (top_db - median_floor_db) >= 10.0 else conf_low,
    )


def build_baseline(
    blocks: list[np.ndarray],
    sample_rate: int,
    mains_freq: int = 50,
    min_fft: int = 32768,
) -> BaselineProfile:
    """Build an ambient baseline spectrum (85th-percentile per bin) from calibration blocks."""
    spectra_db: list[np.ndarray] = []
    freqs_ref: Optional[np.ndarray] = None
    for blk in blocks:
        mono = _to_mono(blk)
        if mono.size < 16:
            continue
        spec = _spectrum(mono, sample_rate, min_fft=min_fft)
        if freqs_ref is None:
            freqs_ref = spec.freqs
            spectra_db.append(spec.db)
        elif spec.db.shape == freqs_ref.shape:
            spectra_db.append(spec.db)

    if not spectra_db or freqs_ref is None:
        n_fft = 1 << int(np.ceil(np.log2(max(4096, min_fft))))
        freqs_ref = np.fft.rfftfreq(n_fft, d=1.0 / max(sample_rate, 1))
        return BaselineProfile(
            sample_rate=sample_rate,
            freqs=freqs_ref,
            short_db=np.full_like(freqs_ref, DB_FLOOR),
            mains_hum_db=DB_FLOOR,
        )

    stacked = np.vstack(spectra_db)
    base_db = np.percentile(stacked, 85, axis=0)
    hum_mask = (freqs_ref >= mains_freq - 3.0) & (freqs_ref <= mains_freq + 3.0)
    base_hum = float(np.max(base_db[hum_mask])) if np.any(hum_mask) else DB_FLOOR
    return BaselineProfile(
        sample_rate=sample_rate,
        freqs=freqs_ref,
        short_db=base_db,
        mains_hum_db=base_hum,
    )


def analyze_block(
    samples: np.ndarray,
    sample_rate: int,
    hum_threshold_db: float = -55.0,
    hum_prominence_db: float = 10.0,
    num_peaks: int = 5,
    mains_freq: int = 50,
    lang: str = "en",
    lf_samples: Optional[np.ndarray] = None,
    baseline: Optional[BaselineProfile] = None,
    baseline_jump_db: float = 10.0,
) -> SignalMetrics:
    """Analyze one audio block and return level, FFT peaks, and interpretation."""
    mono = _to_mono(samples)
    n = mono.size
    h2 = mains_freq * 2
    h3 = mains_freq * 3
    if n < 16 or sample_rate <= 0:
        idle_interp = SignalInterpretation(
            category="IDLE",
            label=t("interp_idle_label", lang),
            detail=t("interp_idle_detail", lang),
            confidence=t("conf_low", lang),
        )
        return SignalMetrics(
            rms=0.0,
            dbfs=DB_FLOOR,
            peak=0.0,
            dominant_freq=0.0,
            top_peaks=[],
            hum_50hz_detected=False,
            hum_50hz_db=DB_FLOOR,
            harmonics_db={h2: DB_FLOOR, h3: DB_FLOOR},
            spectrum_bands=[(label, DB_FLOOR) for label, _, _ in SPECTRUM_BANDS],
            interpretation=idle_interp,
            mains_freq=mains_freq,
        )

    rms = float(np.sqrt(np.mean(mono * mono)))
    peak = float(np.max(np.abs(mono)))
    dbfs = _mag_to_db(rms)

    short = _spectrum(mono, sample_rate, min_fft=32768)
    has_lf = lf_samples is not None and np.size(lf_samples) >= n
    lf_mono = _to_mono(lf_samples) if has_lf else mono
    lf = _spectrum(lf_mono, sample_rate, min_fft=4 * lf_mono.size) if has_lf else short
    lf_unpadded = _spectrum(lf_mono, sample_rate, min_fft=None) if has_lf else _spectrum(mono, sample_rate, min_fft=None)

    nyquist = sample_rate / 2.0
    valid = short.freqs >= 10.0
    median_floor_db = float(np.median(short.db[valid])) if np.any(valid) else DB_FLOOR
    lf_valid = lf.freqs >= 10.0
    lf_floor_db = float(np.median(lf.db[lf_valid])) if np.any(lf_valid) else DB_FLOOR

    tol = min(3.0, max(2.5, 1.0 / max(lf.window_sec, 1e-6)))
    near_f, _ = _band_max(lf, mains_freq - 10.0, mains_freq + 10.0)
    _, hum_db = _band_max(lf, mains_freq - tol, mains_freq + tol)
    hum_detected = (
        hum_db >= hum_threshold_db
        and (hum_db - lf_floor_db) >= hum_prominence_db
        and abs(near_f - mains_freq) <= tol
    )
    harmonics_db = {
        target: _band_max(lf, target - tol, target + tol)[1] for target in (h2, h3)
    }

    alt_mains = 60 if mains_freq == 50 else 50
    _, other_mains_db = _band_max(lf, alt_mains - 2.5, alt_mains + 2.5)

    lf_peaks = _peaks_in_band(lf, 10.0, LF_SPLIT_HZ, min_spacing_hz=5.0, limit=num_peaks)
    hf_peaks = _peaks_in_band(short, LF_SPLIT_HZ, nyquist, min_spacing_hz=12.0, limit=max(num_peaks, 8))
    top_peaks = sorted(lf_peaks + hf_peaks, key=lambda p: p[1], reverse=True)[:num_peaks]
    dominant_freq = top_peaks[0][0] if top_peaks else 0.0

    bands = [
        (label, _band_max(short, f_low, f_high - 1e-9)[1]) for label, f_low, f_high in SPECTRUM_BANDS
    ]

    ctcss_match = decode_ctcss(
        lf_unpadded,
        mains_freq=mains_freq,
        hum_db=hum_db,
        hum_threshold_db=hum_threshold_db,
    )

    interpretation = interpret_signal(
        dbfs=dbfs,
        dominant_freq=dominant_freq,
        top_peaks=top_peaks,
        hum_detected=hum_detected,
        hum_db=hum_db,
        harmonics_db=harmonics_db,
        median_floor_db=median_floor_db,
        mains_freq=mains_freq,
        lang=lang,
        dtmf_peaks=hf_peaks,
        ctcss_match=ctcss_match,
        other_mains_db=other_mains_db,
    )

    # Differential baseline check restricted to >= LF_SPLIT_HZ (300 Hz) on the short block
    # so 85 ms low-frequency mains-hum sidelobes never cause bogus baseline alerts.
    baseline_delta: Optional[tuple[float, float, float]] = None
    if baseline is not None and baseline.short_db.shape == short.db.shape:
        diff = short.db - baseline.short_db
        cand_mask = (short.freqs >= LF_SPLIT_HZ) & (short.db >= -62.0) & (diff >= baseline_jump_db)
        if np.any(cand_mask):
            cand_indices = np.flatnonzero(cand_mask)
            best_i = int(cand_indices[int(np.argmax(diff[cand_indices]))])
            b_freq = float(short.freqs[best_i])
            b_cur_db = float(short.db[best_i])
            b_jump = float(diff[best_i])
            baseline_delta = (b_freq, b_cur_db, b_jump)

            hum_jump = hum_db - baseline.mains_hum_db
            if (
                interpretation.category == "PLN_HUM"
                and not _is_mains_harmonic(b_freq, mains_freq=mains_freq)
                and b_jump >= 12.0
                and hum_jump < 6.0
            ):
                emi_hint = t("emi_hint_high", lang) if b_freq >= 1000.0 else t("emi_hint_mid", lang)
                interpretation = SignalInterpretation(
                    category="EMI_LEAKAGE",
                    label=t("interp_emi_label", lang),
                    detail=(
                        f"+{b_jump:.1f} dB {'above baseline at' if lang == 'en' else 'di atas baseline pada'} "
                        f"{b_freq:.1f} Hz ({b_cur_db:.1f} dBFS) — {emi_hint}"
                    ),
                    confidence=t("conf_high", lang) if b_jump >= 18.0 else t("conf_med", lang),
                )

    return SignalMetrics(
        rms=rms,
        dbfs=dbfs,
        peak=peak,
        dominant_freq=dominant_freq,
        top_peaks=top_peaks,
        hum_50hz_detected=hum_detected,
        hum_50hz_db=hum_db,
        harmonics_db=harmonics_db,
        spectrum_bands=bands,
        interpretation=interpretation,
        mains_freq=mains_freq,
        lf_window_sec=lf.window_sec,
        baseline_delta=baseline_delta,
    )


def format_db_bar(db: float, width: int = 24, min_db: float = -90.0, max_db: float = 0.0) -> str:
    """Render a compact ASCII/Unicode level bar for a dBFS value."""
    clamped = max(min_db, min(max_db, db))
    ratio = (clamped - min_db) / (max_db - min_db)
    filled = int(round(ratio * width))
    return "█" * filled + "░" * (width - filled)
