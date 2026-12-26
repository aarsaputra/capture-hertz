"""Unit tests for JSONL capture logging and audit summarization."""

import json
import numpy as np

from capture_hertz.analyzer import analyze_block
from capture_hertz.logger import CaptureLogger, summarize_log


def _sine(freq: float, duration: float = 1.0, sr: int = 48000, amp: float = 0.3) -> np.ndarray:
    t = np.arange(int(duration * sr)) / sr
    return (amp * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)


def test_capture_logger_and_summarize_log_60hz_and_ctcss(tmp_path):
    log_file = tmp_path / "test_capture.jsonl"
    sr = 48000

    hum60 = _sine(60.0, duration=1.0, sr=sr, amp=0.2)
    hum_metrics = analyze_block(hum60[-4096:], sample_rate=sr, mains_freq=60, lf_samples=hum60)

    ctcss_sig = _sine(88.5, duration=1.0, sr=sr, amp=0.25)
    ctcss_metrics = analyze_block(ctcss_sig[-4096:], sample_rate=sr, mains_freq=60, lf_samples=ctcss_sig)

    dtmf_sig = _sine(770.0, duration=0.25, sr=sr, amp=0.25) + _sine(1336.0, duration=0.25, sr=sr, amp=0.25)
    dtmf_metrics = analyze_block(dtmf_sig[-4096:], sample_rate=sr, mains_freq=60)

    with CaptureLogger(log_file) as logger:
        logger.write(hum_metrics)
        logger.write(ctcss_metrics)
        logger.write(dtmf_metrics)
        logger.write(dtmf_metrics)  # consecutive duplicate digit collapsed in summary

    summary = summarize_log(log_file)
    assert summary["total_blocks"] == 4
    assert summary["mains_freq"] == 60
    assert summary["hum_50hz_hits"] == 1
    assert summary["categories"]["PLN_HUM"] == 1
    assert summary["categories"]["CTCSS_TONE"] == 1
    assert summary["categories"]["DTMF_SIGNAL"] == 2
    assert summary["dtmf_sequence"] == "5"
    assert summary["ctcss_tones"] == [(88.5, 1)]


def test_summarize_legacy_log_without_mains_freq(tmp_path):
    legacy = tmp_path / "legacy.jsonl"
    record = {
        "timestamp": "2026-12-26T22:00:00+08:00",
        "dbfs": -25.0,
        "peak": 0.12,
        "dominant_freq": 50.0,
        "hum_50hz_detected": True,
        "hum_50hz_db": -25.2,
        "category": "PLN_HUM",
    }
    legacy.write_text(json.dumps(record) + "\n", encoding="utf-8")

    summary = summarize_log(legacy)
    assert summary["mains_freq"] == 50
    assert summary["hum_50hz_hits"] == 1
    assert summary["ctcss_tones"] == []


def test_summarize_log_skips_corrupted_json_lines(tmp_path):
    corrupt = tmp_path / "corrupt.jsonl"
    good_line = json.dumps({
        "timestamp": "2026-12-26T22:00:00+08:00",
        "mains_freq": 50,
        "dbfs": -24.0,
        "peak": 0.14,
        "dominant_freq": 50.0,
        "mains_hum_detected": True,
        "mains_hum_db": -24.1,
        "category": "PLN_HUM",
    })
    corrupt.write_text(good_line + "\n{truncated-json\nnot-json\n", encoding="utf-8")

    summary = summarize_log(corrupt)
    assert summary["total_blocks"] == 1
    assert summary["malformed_lines"] == 2
    assert summary["hum_50hz_hits"] == 1
