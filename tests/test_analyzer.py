"""Unit tests for FFT, 50/60 Hz hum, CTCSS under monitor block sizes, and signal interpretation."""

import numpy as np
import pytest

from capture_hertz.analyzer import (
    CTCSS_TONES,
    SessionStats,
    analyze_block,
    format_db_bar,
)


def _sine(freq: float, duration: float = 0.25, sr: int = 48000, amp: float = 0.5) -> np.ndarray:
    t = np.arange(int(duration * sr)) / sr
    return (amp * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)


def test_50hz_hum_and_harmonics_detection():
    sr = 48000
    sig = _sine(50.0, duration=1.0, sr=sr, amp=0.2) + _sine(150.0, duration=1.0, sr=sr, amp=0.05)
    metrics = analyze_block(sig[-4096:], sample_rate=sr, lf_samples=sig)

    assert metrics.hum_50hz_detected is True
    assert 49.0 <= metrics.dominant_freq <= 51.0
    assert metrics.hum_50hz_db > -25.0
    assert metrics.harmonics_db[150] > -40.0
    assert metrics.interpretation.category == "PLN_HUM"


def test_60hz_mains_hum_detection_and_bilingual():
    sr = 48000
    sig = _sine(60.0, duration=1.0, sr=sr, amp=0.2) + _sine(180.0, duration=1.0, sr=sr, amp=0.05)
    m_en = analyze_block(sig[-4096:], sample_rate=sr, mains_freq=60, lang="en", lf_samples=sig)
    m_id = analyze_block(sig[-4096:], sample_rate=sr, mains_freq=60, lang="id", lf_samples=sig)

    assert m_en.hum_50hz_detected is True
    assert m_en.interpretation.category == "PLN_HUM"
    assert "60 Hz" in m_en.interpretation.label
    assert "60 Hz" in m_id.interpretation.label
    assert "Mains Hum" in m_en.interpretation.label
    assert "PLN" in m_id.interpretation.label


@pytest.mark.parametrize("mains_freq", [50, 60])
def test_all_39_ctcss_tones_under_monitor_conditions(mains_freq: int):
    """Every CTCSS tone must decode accurately with a 4096-sample block + 1.0s LF window."""
    sr = 48000
    block_size = 4096
    rng = np.random.default_rng(42)
    noise = (0.0015 * rng.standard_normal(sr)).astype(np.float32)

    for tone in CTCSS_TONES:
        sig = _sine(tone, duration=1.0, sr=sr, amp=0.25) + noise
        metrics = analyze_block(
            sig[-block_size:],
            sample_rate=sr,
            mains_freq=mains_freq,
            lf_samples=sig,
        )
        assert metrics.interpretation.category == "CTCSS_TONE", (
            f"mains={mains_freq}, tone={tone} got {metrics.interpretation.category}"
        )
        assert metrics.interpretation.ctcss_hz == tone


def test_nearby_tones_in_60hz_mode_not_mislabeled_as_mains_hum():
    sr = 48000
    for freq in (67.0, 71.9, 74.4):
        sig = _sine(freq, duration=1.0, sr=sr, amp=0.25)
        metrics = analyze_block(sig[-4096:], sample_rate=sr, mains_freq=60, lf_samples=sig)
        assert metrics.hum_50hz_detected is False
        assert metrics.interpretation.category == "CTCSS_TONE"


def test_ctcss_skipped_when_lf_window_is_too_short():
    """An 85ms block alone must not guess a bogus CTCSS tone from window sidelobes."""
    sr = 48000
    short_sig = _sine(100.0, duration=4096 / sr, sr=sr, amp=0.25)
    metrics = analyze_block(short_sig, sample_rate=sr, mains_freq=50)
    assert metrics.interpretation.category != "CTCSS_TONE"


def test_wobbling_mains_hum_with_5th_harmonic_does_not_false_trigger_ctcss():
    """50 Hz hum slightly drifted to 51.5 Hz + 250 Hz harmonic must stay PLN_HUM, not CTCSS."""
    sr = 48000
    rng = np.random.default_rng(7)
    sig = (
        _sine(51.5, duration=1.0, sr=sr, amp=0.05)
        + _sine(250.5, duration=1.0, sr=sr, amp=0.008)
        + (0.001 * rng.standard_normal(sr)).astype(np.float32)
    )
    metrics = analyze_block(sig[-4096:], sample_rate=sr, mains_freq=50, lf_samples=sig)
    assert metrics.hum_50hz_detected is True
    assert metrics.interpretation.category == "PLN_HUM"
    assert metrics.interpretation.ctcss_hz is None


def test_lf_window_resolves_two_close_low_freq_tones():
    sr = 48000
    sig = _sine(50.0, duration=1.0, sr=sr, amp=0.2) + _sine(56.0, duration=1.0, sr=sr, amp=0.2)
    metrics = analyze_block(sig[-4096:], sample_rate=sr, lf_samples=sig)
    low_peaks = sorted(round(f, 1) for f, _ in metrics.top_peaks if f < 70.0)
    assert any(49.0 <= f <= 51.0 for f in low_peaks)
    assert any(55.0 <= f <= 57.0 for f in low_peaks)


def test_50hz_hum_detected_at_4096_blocksize():
    sr = 48000
    t = np.arange(4096) / sr
    sig = (0.2 * np.sin(2.0 * np.pi * 50.0 * t)).astype(np.float32)
    metrics = analyze_block(sig, sample_rate=sr)

    assert metrics.hum_50hz_detected is True
    assert 48.0 <= metrics.dominant_freq <= 52.0
    assert metrics.interpretation.category == "PLN_HUM"


def test_dtmf_signal_is_decoded_and_interpreted():
    sr = 48000
    sig = _sine(770.0, duration=0.25, sr=sr, amp=0.25) + _sine(1336.0, duration=0.25, sr=sr, amp=0.25)
    metrics = analyze_block(sig[-4096:], sample_rate=sr)

    assert metrics.interpretation.category == "DTMF_SIGNAL"
    assert metrics.interpretation.dtmf_char == "5"


def test_dtmf_rejects_excessive_q24_twist():
    sr = 48000
    # 20 dB twist between low and high tones must not decode as DTMF
    sig = _sine(770.0, duration=0.25, sr=sr, amp=0.35) + _sine(1336.0, duration=0.25, sr=sr, amp=0.025)
    metrics = analyze_block(sig[-4096:], sample_rate=sr)
    assert metrics.interpretation.category != "DTMF_SIGNAL"


def test_ctcss_decodes_alongside_louder_voice_band_audio():
    """Sub-audible 88.5 Hz CTCSS must still decode when 300-3000 Hz speech is 12 dB louder."""
    sr = 48000
    rng = np.random.default_rng(11)
    ctcss = _sine(88.5, duration=1.0, sr=sr, amp=0.06)
    voice = (
        _sine(950.0, duration=1.0, sr=sr, amp=0.25)
        + _sine(1450.0, duration=1.0, sr=sr, amp=0.18)
        + (0.002 * rng.standard_normal(sr)).astype(np.float32)
    )
    sig = ctcss + voice
    metrics = analyze_block(sig[-4096:], sample_rate=sr, mains_freq=50, lf_samples=sig)
    assert metrics.interpretation.category == "CTCSS_TONE"
    assert metrics.interpretation.ctcss_hz == 88.5


def test_male_vocal_fundamental_with_harmonics_is_rejected_as_ctcss():
    """Male vocal F0 at 123.0 Hz with strong 2f (246 Hz) and 3f (369 Hz) harmonics must NOT trigger CTCSS."""
    sr = 48000
    rng = np.random.default_rng(12)
    vocal = (
        _sine(123.0, duration=1.0, sr=sr, amp=0.12)
        + _sine(246.0, duration=1.0, sr=sr, amp=0.10)
        + _sine(369.0, duration=1.0, sr=sr, amp=0.08)
        + (0.001 * rng.standard_normal(sr)).astype(np.float32)
    )
    metrics = analyze_block(vocal[-4096:], sample_rate=sr, mains_freq=50, lf_samples=vocal)
    assert metrics.interpretation.category != "CTCSS_TONE"
    assert metrics.interpretation.ctcss_hz is None


def test_single_audio_tone_is_interpreted_as_cable_tone():
    sr = 48000
    sig = _sine(800.0, duration=0.25, sr=sr, amp=0.4)
    metrics = analyze_block(sig, sample_rate=sr)

    assert metrics.hum_50hz_detected is False
    assert 790.0 <= metrics.dominant_freq <= 810.0
    assert metrics.interpretation.category == "AUDIO_TONE"


def test_multi_peak_high_freq_is_interpreted_as_emi_leakage():
    sr = 48000
    sig = (
        _sine(3200.0, duration=0.25, sr=sr, amp=0.1)
        + _sine(6400.0, duration=0.25, sr=sr, amp=0.09)
        + _sine(9600.0, duration=0.25, sr=sr, amp=0.08)
    )
    metrics = analyze_block(sig, sample_rate=sr)

    assert metrics.interpretation.category == "EMI_LEAKAGE"


def test_silence_returns_low_dbfs_and_idle():
    sig = np.zeros(4096, dtype=np.float32)
    metrics = analyze_block(sig, sample_rate=48000)

    assert metrics.hum_50hz_detected is False
    assert metrics.dbfs <= -95.0
    assert metrics.rms == 0.0
    assert metrics.interpretation.category == "IDLE"


def test_stereo_input_is_averaged_to_mono():
    sr = 48000
    mono = _sine(250.0, duration=0.25, sr=sr, amp=0.3)
    stereo = np.column_stack([mono, mono])
    metrics = analyze_block(stereo, sample_rate=sr)

    assert 240.0 <= metrics.dominant_freq <= 260.0
    assert metrics.rms > 0.1


def test_format_db_bar_bounds():
    assert format_db_bar(-90.0, width=10) == "░" * 10
    assert format_db_bar(0.0, width=10) == "█" * 10


def test_session_stats_counters():
    sr = 48000
    stats = SessionStats()
    m_hum = analyze_block(_sine(50.0, duration=0.5, sr=sr, amp=0.2), sample_rate=sr)
    m_emi = analyze_block(
        _sine(3200.0, duration=0.25, sr=sr, amp=0.1) + _sine(6400.0, duration=0.25, sr=sr, amp=0.09),
        sample_rate=sr,
    )
    m_dtmf = analyze_block(
        _sine(770.0, duration=0.25, sr=sr, amp=0.25) + _sine(1336.0, duration=0.25, sr=sr, amp=0.25),
        sample_rate=sr,
    )

    stats.update(m_hum)
    stats.update(m_emi)
    stats.update(m_emi)
    stats.update(m_dtmf)
    stats.update(m_dtmf)  # consecutive duplicate DTMF key should not repeat

    assert stats.total_blocks == 5
    assert stats.category_counts["PLN_HUM"] == 1
    assert stats.category_counts["EMI_LEAKAGE"] == 2
    assert stats.category_counts["DTMF_SIGNAL"] == 2
    assert stats.dtmf_history == ["5"]
    assert stats.max_dbfs > -20.0
