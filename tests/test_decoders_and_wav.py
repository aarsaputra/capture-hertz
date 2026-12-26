"""Unit and CLI tests for Morse CW, NEC/SIRC IR decoders, baseline EMI, and offline WAV analysis."""

from click.testing import CliRunner
import numpy as np
from scipy.io import wavfile
from scipy.signal import butter, lfilter

from capture_hertz.analyzer import analyze_block, build_baseline
from capture_hertz.cli import main
from capture_hertz.decoders import MORSE_TO_CHAR, decode_ir_pulses, decode_morse_audio
from capture_hertz.prober import measure_lockin_response, synthesize_stimulus
from capture_hertz.wav_analyzer import analyze_wav_file


CHAR_TO_MORSE = {v: k for k, v in MORSE_TO_CHAR.items()}


def _synth_morse(text: str, sr: int = 48000, dot_sec: float = 0.055, freq: float = 750.0) -> np.ndarray:
    """Synthesize a keyed CW audio waveform for testing."""
    dot_n = int(round(dot_sec * sr))
    pieces: list[np.ndarray] = [np.zeros(dot_n * 3, dtype=np.float32)]

    def tone(units: int) -> np.ndarray:
        n = dot_n * units
        t = np.arange(n) / sr
        env = np.ones(n, dtype=np.float32)
        ramp = min(int(0.003 * sr), n // 4)
        if ramp > 1:
            env[:ramp] = np.linspace(0.0, 1.0, ramp)
            env[-ramp:] = np.linspace(1.0, 0.0, ramp)
        return (0.4 * env * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)

    words = text.upper().split(" ")
    for w_i, word in enumerate(words):
        for c_i, ch in enumerate(word):
            code = CHAR_TO_MORSE[ch]
            for s_i, sym in enumerate(code):
                pieces.append(tone(3 if sym == "-" else 1))
                if s_i + 1 < len(code):
                    pieces.append(np.zeros(dot_n, dtype=np.float32))
            if c_i + 1 < len(word):
                pieces.append(np.zeros(dot_n * 3, dtype=np.float32))
        if w_i + 1 < len(words):
            pieces.append(np.zeros(dot_n * 7, dtype=np.float32))

    pieces.append(np.zeros(dot_n * 3, dtype=np.float32))
    return np.concatenate(pieces)


def _synth_nec_pulses(address: int, command: int, sr: int = 48000, carrier_38k: bool = False) -> np.ndarray:
    """Synthesize a 32-bit NEC IR frame (either baseband envelope or 38 kHz modulated)."""
    raw32 = (
        (address & 0xFF)
        | (((~address) & 0xFF) << 8)
        | ((command & 0xFF) << 16)
        | (((~command) & 0xFF) << 24)
    )
    runs_us: list[tuple[bool, float]] = [(False, 4000.0), (True, 9000.0), (False, 4500.0)]
    for bit_idx in range(32):
        bit = (raw32 >> bit_idx) & 1
        runs_us.append((True, 562.5))
        runs_us.append((False, 1687.5 if bit else 562.5))
    runs_us.append((True, 562.5))
    runs_us.append((False, 6000.0))

    segs: list[np.ndarray] = []
    for is_mark, us in runs_us:
        n = max(1, int(round((us / 1_000_000.0) * sr)))
        if not is_mark:
            segs.append(np.zeros(n, dtype=np.float32))
        elif carrier_38k:
            t = np.arange(n) / sr
            segs.append((0.6 * np.sin(2.0 * np.pi * 38000.0 * t)).astype(np.float32))
        else:
            segs.append(np.full(n, 0.6, dtype=np.float32))
    return np.concatenate(segs)


def _synth_sirc12_pulses(address: int, command: int, sr: int = 48000) -> np.ndarray:
    """Synthesize a 12-bit Sony SIRC IR frame (7-bit cmd + 5-bit addr, LSB first)."""
    raw12 = (command & 0x7F) | ((address & 0x1F) << 7)
    runs_us: list[tuple[bool, float]] = [(False, 3000.0), (True, 2400.0), (False, 600.0)]
    for b_i in range(12):
        bit = (raw12 >> b_i) & 1
        runs_us.append((True, 1200.0 if bit else 600.0))
        runs_us.append((False, 600.0))
    runs_us.append((False, 5000.0))

    segs = [
        np.full(max(1, int(round((us / 1_000_000.0) * sr))), 0.5 if m else 0.0, dtype=np.float32)
        for m, us in runs_us
    ]
    return np.concatenate(segs)


def test_morse_cw_decoder_with_50hz_interference():
    sr = 48000
    cw = _synth_morse("SOS 73", sr=sr, dot_sec=0.05, freq=750.0)
    t = np.arange(cw.size) / sr
    # Add 50 Hz mains hum and slight Gaussian noise
    noisy = cw + (0.04 * np.sin(2.0 * np.pi * 50.0 * t)).astype(np.float32)
    text, carrier = decode_morse_audio(noisy, sample_rate=sr)

    assert text == "SOS 73"
    assert 740.0 <= carrier <= 760.0


def test_morse_cw_ignores_continuous_tone_and_silence():
    sr = 48000
    t = np.arange(sr) / sr
    continuous = (0.4 * np.sin(2.0 * np.pi * 800.0 * t)).astype(np.float32)
    assert decode_morse_audio(continuous, sample_rate=sr) == ("", 0.0)
    assert decode_morse_audio(np.zeros(sr, dtype=np.float32), sample_rate=sr) == ("", 0.0)


def test_nec_ir_decoder_baseband_inverted_and_38khz_carrier():
    # 1. Normal baseband polarity @ 48 kHz
    nec_pos = _synth_nec_pulses(address=0x04, command=0x1A, sr=48000, carrier_38k=False)
    frames_pos = decode_ir_pulses(nec_pos, sample_rate=48000)
    assert len(frames_pos) == 1
    assert frames_pos[0].protocol == "NEC"
    assert frames_pos[0].address == 0x04
    assert frames_pos[0].command == 0x1A
    assert frames_pos[0].valid_checksum is True

    # 2. Inverted polarity (anode/cathode reversed on 3.5mm jack)
    frames_neg = decode_ir_pulses(-nec_pos, sample_rate=48000)
    assert len(frames_neg) == 1
    assert frames_neg[0].address == 0x04
    assert frames_neg[0].command == 0x1A

    # 3. Raw 38 kHz modulated carrier @ 96 kHz sample rate
    nec_38k = _synth_nec_pulses(address=0x08, command=0x3C, sr=96000, carrier_38k=True)
    frames_38k = decode_ir_pulses(nec_38k, sample_rate=96000)
    assert len(frames_38k) == 1
    assert frames_38k[0].address == 0x08
    assert frames_38k[0].command == 0x3C


def test_sony_sirc12_ir_decoder():
    sig = _synth_sirc12_pulses(address=0x01, command=0x15, sr=48000)
    frames = decode_ir_pulses(sig, sample_rate=48000)
    assert len(frames) == 1
    assert frames[0].protocol == "SIRC-12"
    assert frames[0].address == 0x01
    assert frames[0].command == 0x15


def test_ir_decoders_survive_ac_coupling_high_pass_filter():
    """AC-coupled 3.5mm jacks (e.g. 1 uF + 2.2 kOhm => ~72 Hz HPF) droop rectangular pulses."""
    sr = 48000
    nec = _synth_nec_pulses(address=0x04, command=0x1A, sr=sr)
    sirc = _synth_sirc12_pulses(address=0x01, command=0x15, sr=sr)

    for fc in (40.0, 75.0, 140.0):
        b, a = butter(1, fc / (sr / 2.0), btype="high")
        nec_ac = lfilter(b, a, nec).astype(np.float32)
        sirc_ac = lfilter(b, a, sirc).astype(np.float32)

        f_nec = decode_ir_pulses(nec_ac, sample_rate=sr)
        assert len(f_nec) == 1, f"NEC failed at HPF fc={fc} Hz"
        assert f_nec[0].address == 0x04 and f_nec[0].command == 0x1A

        f_sirc = decode_ir_pulses(sirc_ac, sample_rate=sr)
        assert len(f_sirc) == 1, f"SIRC failed at HPF fc={fc} Hz"
        assert f_sirc[0].address == 0x01 and f_sirc[0].command == 0x15


def test_realistic_38khz_photodiode_through_adc_antialias_and_ac_coupling():
    """Unipolar 38 kHz photodiode current -> 18 kHz ADC LPF -> 48 kHz ADC -> 75 Hz AC coupling."""
    sr_hi = 192000
    sr = 48000
    nec_raw = _synth_nec_pulses(address=0x09, command=0x45, sr=sr_hi, carrier_38k=True)
    unipolar = np.maximum(0.0, nec_raw)  # photodiode conducts only positive optical intensity
    b_lp, a_lp = butter(4, 18000.0 / (sr_hi / 2.0), btype="low")
    decimated = lfilter(b_lp, a_lp, unipolar)[::4]
    b_hp, a_hp = butter(1, 75.0 / (sr / 2.0), btype="high")
    t = np.arange(decimated.size) / sr
    captured = (lfilter(b_hp, a_hp, decimated) + 0.01 * np.sin(2.0 * np.pi * 50.0 * t)).astype(np.float32)

    frames = decode_ir_pulses(captured, sample_rate=sr)
    assert len(frames) == 1
    assert frames[0].address == 0x09
    assert frames[0].command == 0x45


def test_active_lockin_probe_measures_11_to_1_divider_attenuation_and_phase():
    """Quadrature lock-in at 226 Hz rejects strong 50 Hz hum and measures exact 11:1 (-20.83 dB) gain."""
    sr = 48000
    freq = 226.0
    tx_amp = 0.44
    _ = synthesize_stimulus(freq, duration_sec=0.6, sample_rate=sr, tx_amp=tx_amp)

    n = int(0.6 * sr)
    t = np.arange(n) / sr
    # Simulated 11:1 voltage divider (10k + 1k => gain = 1/11) with -45 deg phase shift + strong 50 Hz hum
    rx = (
        (tx_amp / 11.0) * np.cos(2.0 * np.pi * freq * t - np.pi / 4.0)
        + 0.12 * np.sin(2.0 * np.pi * 50.0 * t)
    ).astype(np.float32)

    res = measure_lockin_response(rx, sample_rate=sr, freq_hz=freq, tx_amp=tx_amp)
    assert abs(res.gain_db - (-20.83)) <= 0.25
    assert abs(res.phase_deg - (-45.0)) <= 1.5
    assert res.snr_db >= 25.0


def test_lockin_probe_reports_negative_snr_honestly_and_handles_split_devices(monkeypatch):
    import sounddevice as sd
    from capture_hertz.prober import run_active_probe

    sr = 48000
    rng = np.random.default_rng(99)
    # Signal buried below noise floor -> SNR can be negative (not clamped to 0.0)
    buried = (0.05 * rng.standard_normal(int(0.5 * sr))).astype(np.float32)
    res_buried = measure_lockin_response(buried, sample_rate=sr, freq_hz=1000.0, tx_amp=0.4)
    assert res_buried.snr_db < 10.0

    captured_kwargs = {}

    def fake_playrec(tx_buf, **kwargs):
        captured_kwargs.update(kwargs)
        # Verify mono input capture (no hardcoded input_mapping=[1])
        assert "input_mapping" not in kwargs
        assert kwargs["channels"] == 1
        return (0.1 * tx_buf[:, 0:1]).astype(np.float32)

    monkeypatch.setattr(sd, "playrec", fake_playrec)
    monkeypatch.setattr(sd, "query_devices", lambda idx=None: {"max_output_channels": 2})

    out = run_active_probe([226.0, 1000.0], duration_per_tone=0.3, sample_rate=sr, in_device=3, out_device=7)
    assert len(out) == 2
    assert captured_kwargs["device"] == (3, 7)
    assert abs(out[0].gain_db - (-20.0)) <= 0.5


def test_long_10s_wav_analyzes_quickly_without_oom(tmp_path):
    import time
    sr = 48000
    t = np.arange(10 * sr) / sr
    sig = (0.15 * np.sin(2.0 * np.pi * 50.0 * t)).astype(np.float32)
    wav_path = tmp_path / "ten_sec.wav"
    wavfile.write(str(wav_path), sr, (sig * 32767.0).astype(np.int16))

    t0 = time.perf_counter()
    report = analyze_wav_file(wav_path, mains_freq=50)
    elapsed = time.perf_counter() - t0
    assert report.total_blocks >= 110
    assert report.hum_rate_pct >= 90.0
    assert elapsed < 6.0


def test_baseline_differential_emi_overrides_static_room_hum():
    sr = 48000
    rng = np.random.default_rng(123)
    # Room has strong static 50 Hz hum (amp=0.2) + quiet floor
    cal_blocks = []
    for i in range(8):
        t = (np.arange(4096) + i * 4096) / sr
        blk = 0.2 * np.sin(2.0 * np.pi * 50.0 * t) + 0.0005 * rng.standard_normal(4096)
        cal_blocks.append(blk.astype(np.float32))

    baseline = build_baseline(cal_blocks, sample_rate=sr, mains_freq=50)

    # Target device introduces a weaker 3200 Hz switching EMI spike (amp=0.015)
    t_full = np.arange(sr) / sr
    with_target = (
        0.2 * np.sin(2.0 * np.pi * 50.0 * t_full)
        + 0.015 * np.sin(2.0 * np.pi * 3200.0 * t_full)
        + 0.0005 * rng.standard_normal(sr)
    ).astype(np.float32)

    # Without baseline, strong 50 Hz hum dominates classification
    m_no_base = analyze_block(with_target[-4096:], sample_rate=sr, lf_samples=with_target)
    assert m_no_base.interpretation.category == "PLN_HUM"

    # With baseline, the +30+ dB jump at 3200 Hz is flagged as EMI_LEAKAGE!
    m_with_base = analyze_block(
        with_target[-4096:], sample_rate=sr, lf_samples=with_target, baseline=baseline
    )
    assert m_with_base.baseline_delta is not None
    b_freq, _, b_jump = m_with_base.baseline_delta
    assert 3180.0 <= b_freq <= 3220.0
    assert b_jump >= 20.0
    assert m_with_base.interpretation.category == "EMI_LEAKAGE"


def test_offline_wav_analyzer_and_bilingual_cli_command(tmp_path):
    sr = 48000
    cw = _synth_morse("HI", sr=sr, dot_sec=0.05, freq=700.0)
    pcm16 = (np.clip(cw, -1.0, 1.0) * 32767.0).astype(np.int16)
    wav_path = tmp_path / "morse_hi.wav"
    wavfile.write(str(wav_path), sr, pcm16)

    report = analyze_wav_file(wav_path, mains_freq=50)
    assert report.morse_text == "HI"
    assert report.total_blocks > 0

    runner = CliRunner()
    res_en = runner.invoke(main, ["--lang", "en", "analyze", str(wav_path)])
    assert res_en.exit_code == 0
    assert "Offline WAV Signal Analysis" in res_en.output
    assert "Morse (CW)" in res_en.output
    assert "HI" in res_en.output

    res_id = runner.invoke(main, ["--lang", "id", "analyze", str(wav_path)])
    assert res_id.exit_code == 0
    assert "Analisis Sinyal File WAV" in res_id.output
    assert "Kode Morse (CW)" in res_id.output
    assert "HI" in res_id.output
