"""CLI and TUI rendering tests (opt-in RPM, bilingual audit localization)."""

import io
import numpy as np
from click.testing import CliRunner
from rich.console import Console

from capture_hertz.analyzer import SessionStats, analyze_block
from capture_hertz.cli import _build_monitor_view, main
from capture_hertz.logger import CaptureLogger


def _sine(freq: float, duration: float = 1.0, sr: int = 48000, amp: float = 0.25) -> np.ndarray:
    t = np.arange(int(duration * sr)) / sr
    return (amp * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)


def test_rpm_is_hidden_by_default_and_shown_when_enabled():
    sr = 48000
    sig = _sine(50.0, duration=1.0, sr=sr)
    metrics = analyze_block(sig[-4096:], sample_rate=sr, lf_samples=sig)
    stats = SessionStats()
    stats.update(metrics)

    buf_default = io.StringIO()
    Console(file=buf_default, width=100, force_terminal=False).print(
        _build_monitor_view(metrics, "TestDevice", sr, -55.0, lang="en", session_stats=stats)
    )
    assert "RPM" not in buf_default.getvalue()

    buf_rpm = io.StringIO()
    Console(file=buf_rpm, width=100, force_terminal=False).print(
        _build_monitor_view(
            metrics, "TestDevice", sr, -55.0, lang="en", session_stats=stats, rpm_ppr=2
        )
    )
    text_rpm = buf_rpm.getvalue()
    assert "1,500 RPM" in text_rpm
    assert "2 pulse(s) per rev" in text_rpm


def test_cli_audit_is_fully_localized_in_en_and_id(tmp_path):
    log_path = tmp_path / "sample.jsonl"
    sr = 48000
    sig = _sine(60.0, duration=1.0, sr=sr)
    metrics = analyze_block(sig[-4096:], sample_rate=sr, mains_freq=60, lf_samples=sig)
    with CaptureLogger(log_path) as logger:
        logger.write(metrics)

    runner = CliRunner()
    res_en = runner.invoke(main, ["--lang", "en", "audit", str(log_path)])
    assert res_en.exit_code == 0
    assert "Total Blocks" in res_en.output
    assert "Mains 60 Hz Hits" in res_en.output

    res_id = runner.invoke(main, ["--lang", "id", "audit", str(log_path)])
    assert res_id.exit_code == 0
    assert "Total Blok" in res_id.output
    assert "Deteksi 60 Hz" in res_id.output
    assert "Total Blocks" not in res_id.output
    assert "Mains Hum Hits" not in res_id.output


def test_cli_rejects_too_small_blocksize_and_lf_window():
    runner = CliRunner()
    res_b = runner.invoke(main, ["monitor", "--blocksize", "512"])
    assert res_b.exit_code != 0

    res_lf = runner.invoke(main, ["monitor", "--lf-window", "0.5"])
    assert res_lf.exit_code != 0
