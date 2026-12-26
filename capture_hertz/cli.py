"""Bilingual CLI and interactive Rich TUI for Capture Hertz."""

from __future__ import annotations

from collections import deque
import math
from pathlib import Path
import queue
import sys
import time
from typing import Any, Optional

import click
import numpy as np
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.prompt import FloatPrompt, IntPrompt, Prompt
from rich.table import Table
from rich.text import Text
import sounddevice as sd

from capture_hertz import __version__
from capture_hertz.analyzer import (
    BaselineProfile,
    SessionStats,
    SignalInterpretation,
    SignalMetrics,
    analyze_block,
    build_baseline,
    format_db_bar,
)
from capture_hertz.decoders import decode_ir_pulses, decode_morse_audio
from capture_hertz.hardware import (
    AudioInputDevice,
    detect_jack_status,
    list_input_devices,
    resolve_sample_rate,
)
from capture_hertz.i18n import SUPPORTED_LANGS, t
from capture_hertz.logger import CaptureLogger, default_log_path, summarize_log
from capture_hertz.prober import ToneProbeResult, run_active_probe
from capture_hertz.recorder import default_recording_path, record_wav
from capture_hertz.wav_analyzer import WavAnalysisReport, analyze_wav_file

console = Console()


def print_safety_banner(lang: str = "en") -> None:
    """Display mandatory hardware & electrical safety warning."""
    warning = Text()
    body = t("safety_body", lang)
    first_line, rest = body.split("\n", 1)
    warning.append(first_line + "\n", style="bold red")
    warning.append(rest)
    console.print(Panel(warning, title=t("safety_title", lang), border_style="red"))


def render_hardware_report(devices: list[AudioInputDevice], lang: str = "en") -> None:
    """Print input device table, jack detection status, and OS audio hints."""
    jack = detect_jack_status(lang=lang)

    status_style = {
        "external_active": "bold green",
        "external_available": "bold yellow",
        "internal_only": "bold yellow",
        "unknown": "bold cyan",
    }.get(jack.status, "white")

    jack_lines = Text()
    jack_lines.append(t("jack_status_label", lang), style="bold")
    jack_lines.append(jack.summary + "\n", style=status_style)
    if jack.source_name:
        jack_lines.append(t("active_source_label", lang, source=jack.source_name) + "\n", style="dim")
    if jack.has_noise_filter:
        jack_lines.append(t("noise_filter_warn", lang) + "\n", style="bold yellow")
    else:
        jack_lines.append(t("noise_filter_tip", lang) + "\n", style="dim")
    for hint in jack.hints:
        jack_lines.append(f"• {hint}\n", style="cyan")

    console.print(Panel(jack_lines, title=t("jack_panel_title", lang), border_style="cyan"))

    table = Table(title=t("devices_table_title", lang), show_lines=False)
    table.add_column(t("col_id", lang), justify="right", style="bold cyan")
    table.add_column(t("col_name", lang), style="white")
    table.add_column(t("col_hostapi", lang), style="magenta")
    table.add_column(t("col_ch", lang), justify="right")
    table.add_column(t("col_rates", lang), style="green")
    table.add_column(t("col_default", lang), justify="center")

    for dev in devices:
        rates_str = ", ".join(str(r) for r in dev.supported_samplerates) or str(dev.default_samplerate)
        table.add_row(
            str(dev.index),
            dev.name,
            dev.hostapi,
            str(dev.max_input_channels),
            rates_str,
            "★" if dev.is_default else "",
        )

    console.print(table)


def _build_monitor_view(
    metrics: SignalMetrics,
    device_name: str,
    sample_rate: int,
    hum_threshold_db: float,
    lang: str = "en",
    session_stats: Optional[SessionStats] = None,
    rpm_ppr: Optional[int] = None,
    has_baseline: bool = False,
) -> Panel:
    """Build the Rich Live dashboard panel for real-time signal monitoring."""
    level_color = "green"
    if metrics.dbfs > -12.0:
        level_color = "red"
    elif metrics.dbfs > -30.0:
        level_color = "yellow"

    level_bar = format_db_bar(metrics.dbfs, width=30)
    level_text = Text()
    level_text.append(t("level_label", lang), style="bold")
    level_text.append(f"[{level_bar}] ", style=level_color)
    level_text.append(
        f"{metrics.dbfs:6.1f} dBFS  |  Peak: {metrics.peak:.4f}  |  RMS: {metrics.rms:.4f}",
        style="white",
    )

    mains = metrics.mains_freq
    h2, h3 = mains * 2, mains * 3
    hum_text = Text()
    hum_text.append(t("hum_label", lang, mains=mains), style="bold")
    if metrics.hum_50hz_detected:
        hum_text.append(t("hum_strong", lang, db=metrics.hum_50hz_db), style="bold green")
    else:
        hum_text.append(
            t("hum_weak", lang, db=metrics.hum_50hz_db, thresh=hum_threshold_db),
            style="dim",
        )
    hum_text.append(
        "\n"
        + t(
            "harmonics_line",
            lang,
            h2=h2,
            db2=metrics.harmonics_db.get(h2, -100.0),
            h3=h3,
            db3=metrics.harmonics_db.get(h3, -100.0),
        ),
        style="cyan",
    )

    interp = metrics.interpretation
    interp_style = {
        "PLN_HUM": "bold green",
        "EMI_LEAKAGE": "bold yellow",
        "DTMF_SIGNAL": "bold magenta",
        "CTCSS_TONE": "bold blue",
        "AUDIO_TONE": "bold cyan",
        "IDLE": "dim white",
    }.get(interp.category, "white")

    interp_text = Text()
    interp_text.append(t("interp_label", lang), style="bold")
    interp_text.append(f"{interp.label} ", style=interp_style)
    interp_text.append(t("confidence_label", lang, conf=interp.confidence) + "\n", style="dim")
    interp_text.append(f"  ↳ {interp.detail}", style="white")
    interp_panel = Panel(interp_text, border_style="green" if interp.category != "IDLE" else "dim")

    stats = session_stats or SessionStats()
    counts = stats.category_counts
    session_text = Text()
    session_text.append(t("session_label", lang), style="bold cyan")
    session_text.append(
        t(
            "session_counts",
            lang,
            total=stats.total_blocks,
            hum=counts.get("PLN_HUM", 0),
            emi=counts.get("EMI_LEAKAGE", 0),
            dtmf=counts.get("DTMF_SIGNAL", 0),
            ctcss=counts.get("CTCSS_TONE", 0),
            tone=counts.get("AUDIO_TONE", 0),
            idle=counts.get("IDLE", 0),
        )
        + "\n",
        style="white",
    )
    session_text.append(
        t(
            "session_extra",
            lang,
            max_db=stats.max_dbfs,
            dropped=stats.dropped_blocks,
            lf=metrics.lf_window_sec,
        ),
        style="dim",
    )
    if stats.dtmf_history:
        session_text.append(
            t("session_dtmf_hist", lang, seq=" ".join(stats.dtmf_history)),
            style="bold magenta",
        )
    if has_baseline:
        if metrics.baseline_delta is not None:
            b_freq, b_db, b_jump = metrics.baseline_delta
            session_text.append(
                t("session_baseline_spike", lang, jump=b_jump, freq=b_freq, db=b_db, cnt=stats.baseline_anomalies),
                style="bold yellow",
            )
        else:
            session_text.append(
                t("session_baseline_clean", lang, cnt=stats.baseline_anomalies),
                style="dim",
            )
    if rpm_ppr:
        session_text.append(
            t(
                "session_rpm",
                lang,
                rpm=metrics.dominant_freq * 60.0 / rpm_ppr,
                dom=metrics.dominant_freq,
                ppr=rpm_ppr,
            ),
            style="bold yellow",
        )
    if stats.morse_text:
        session_text.append(t("session_morse", lang, txt=stats.morse_text), style="bold cyan")
    if stats.ir_history:
        session_text.append(
            t("session_ir", lang, frames=", ".join(stats.ir_history[-4:])),
            style="bold green",
        )
    session_panel = Panel(session_text, border_style="cyan")

    peaks_table = Table(title=t("peaks_title", lang), expand=True)
    peaks_table.add_column(t("col_rank", lang), justify="right", width=6)
    peaks_table.add_column(t("col_freq", lang), justify="right", style="bold cyan")
    peaks_table.add_column(t("col_amp", lang), justify="right", style="yellow")

    if metrics.top_peaks:
        for idx, (freq, db) in enumerate(metrics.top_peaks, start=1):
            peaks_table.add_row(str(idx), f"{freq:8.2f} Hz", f"{db:6.1f} dB")
    else:
        peaks_table.add_row("-", "0.00 Hz", "-100.0 dB")

    spec_table = Table(title=t("spec_title", lang), expand=True)
    spec_table.add_column(t("col_band", lang), style="magenta", width=12)
    spec_table.add_column(t("col_level", lang), width=28)
    spec_table.add_column(t("col_dbfs", lang), justify="right", width=9)

    for label, band_db in metrics.spectrum_bands:
        bar = format_db_bar(band_db, width=24)
        bar_style = "green" if band_db > -50 else "dim white"
        spec_table.add_row(label, Text(bar, style=bar_style), f"{band_db:6.1f}")

    footer = Text(
        t("monitor_footer", lang, dev=device_name, sr=sample_rate, dom=metrics.dominant_freq),
        style="dim",
    )

    content = Group(level_text, hum_text, interp_panel, session_panel, peaks_table, spec_table, footer)
    return Panel(content, title=t("monitor_title", lang), border_style="blue")


def run_monitor(
    device_index: Optional[int] = None,
    sample_rate: int = 48000,
    block_size: int = 4096,
    hum_threshold_db: float = -55.0,
    mains_freq: int = 50,
    log_path: Optional[Path] = None,
    lang: str = "en",
    lf_window_sec: float = 1.0,
    duration_sec: Optional[float] = None,
    rpm_ppr: Optional[int] = None,
    baseline_sec: float = 0.0,
    decode_pulses: bool = True,
) -> Optional[tuple[SignalMetrics, SessionStats, str, int]]:
    """Run real-time capture with race-free single-threaded Rich rendering & in-band gap markers."""
    devices = sd.query_devices()
    resolved_idx = sd.default.device[0] if device_index is None else device_index
    if resolved_idx is None or resolved_idx < 0 or resolved_idx >= len(devices):
        console.print(f"[bold red]{t('invalid_device', lang)}[/bold red]")
        return None

    dev_info = devices[resolved_idx]
    dev_name = str(dev_info.get("name", f"Device {resolved_idx}"))
    active_sr = resolve_sample_rate(resolved_idx, sample_rate)

    # In-band queue: items are ("block", np.ndarray) or ("gap", dropped_count).
    # Callback drops NEWEST on overflow and never mutates SessionStats or older queued items.
    audio_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=16)
    pending_drops = 0

    def callback(indata: np.ndarray, frames: int, time_info: object, status: sd.CallbackFlags) -> None:
        nonlocal pending_drops
        if status.input_overflow:
            pending_drops += 1
        if pending_drops > 0:
            try:
                audio_queue.put_nowait(("gap", pending_drops))
                pending_drops = 0
            except queue.Full:
                pending_drops += 1
                return
        try:
            audio_queue.put_nowait(("block", indata.copy()))
        except queue.Full:
            pending_drops += 1

    console.print(
        f"[cyan]{t('starting_monitor', lang, idx=resolved_idx, name=dev_name, sr=active_sr, mains=mains_freq)}[/cyan]"
    )
    if log_path is not None:
        console.print(f"[green]{t('logging_to', lang)}[/green] {log_path}")
    console.print(f"[dim]{t('quick_test_tip', lang)}[/dim]")

    session_stats = SessionStats()
    lf_blocks = max(1, math.ceil(lf_window_sec * active_sr / block_size))
    history: deque[np.ndarray] = deque(maxlen=lf_blocks)
    morse_blocks = max(1, math.ceil(2.5 * active_sr / block_size))
    morse_history: deque[np.ndarray] = deque(maxlen=morse_blocks)
    dsp_times_ms: list[float] = []

    baseline_profile: Optional[BaselineProfile] = None
    cal_blocks_needed = math.ceil(baseline_sec * active_sr / block_size) if baseline_sec > 0 else 0

    # CTCSS persistence state (require >= 3 consecutive LF windows matching the same tone)
    ctcss_last: Optional[float] = None
    ctcss_streak = 0

    metrics = analyze_block(
        np.zeros(block_size, dtype=np.float32),
        active_sr,
        hum_threshold_db,
        mains_freq=mains_freq,
        lang=lang,
    )

    def view() -> Panel:
        return _build_monitor_view(
            metrics,
            dev_name,
            active_sr,
            hum_threshold_db,
            lang=lang,
            session_stats=session_stats,
            rpm_ppr=rpm_ppr,
            has_baseline=(baseline_profile is not None),
        )

    logger_ctx = (
        CaptureLogger(log_path, sample_rate=active_sr, device_name=dev_name)
        if log_path is not None
        else None
    )
    live: Optional[Live] = None
    try:
        if logger_ctx is not None:
            logger_ctx.__enter__()
        try:
            with sd.InputStream(
                device=resolved_idx,
                channels=1,
                samplerate=active_sr,
                blocksize=block_size,
                dtype="float32",
                callback=callback,
            ):
                if cal_blocks_needed > 0:
                    console.print(f"[yellow]{t('calibrating_baseline', lang, sec=baseline_sec)}[/yellow]")
                    cal_blocks: list[np.ndarray] = []
                    while len(cal_blocks) < cal_blocks_needed:
                        try:
                            kind, payload = audio_queue.get(timeout=0.8)
                        except queue.Empty:
                            continue
                        if kind == "gap":
                            session_stats.dropped_blocks += int(payload)
                            continue
                        cal_blocks.append(payload[:, 0] if payload.ndim > 1 else payload)
                    baseline_profile = build_baseline(cal_blocks, active_sr, mains_freq=mains_freq)
                    console.print(
                        f"[bold green]{t('baseline_ready', lang, mains=mains_freq, db=baseline_profile.mains_hum_db)}[/bold green]"
                    )

                # Synchronous single-threaded Rich Live (auto_refresh=False eliminates SessionStats races)
                live = Live(view(), console=console, auto_refresh=False, screen=False)
                live.start()
                last_render = 0.0
                render_interval = 0.14  # ~7 Hz UI refresh
                deadline = time.monotonic() + duration_sec if duration_sec else None

                while deadline is None or time.monotonic() < deadline:
                    try:
                        kind, payload = audio_queue.get(timeout=0.5)
                    except queue.Empty:
                        continue

                    if kind == "gap":
                        session_stats.dropped_blocks += int(payload)
                        history.clear()
                        morse_history.clear()
                        ctcss_last = None
                        ctcss_streak = 0
                        continue

                    t0 = time.perf_counter()
                    mono_block = payload[:, 0] if payload.ndim > 1 else payload
                    history.append(mono_block)
                    lf_buf = np.concatenate(history)
                    raw_metrics = analyze_block(
                        mono_block,
                        sample_rate=active_sr,
                        hum_threshold_db=hum_threshold_db,
                        mains_freq=mains_freq,
                        lang=lang,
                        lf_samples=lf_buf,
                        baseline=baseline_profile,
                    )

                    # Enforce CTCSS persistence across >= 3 consecutive blocks (~1.2s continuous tone)
                    hz = raw_metrics.interpretation.ctcss_hz
                    if hz is not None:
                        if hz == ctcss_last:
                            ctcss_streak += 1
                        else:
                            ctcss_last = hz
                            ctcss_streak = 1
                        if ctcss_streak < 3:
                            raw_metrics.interpretation = SignalInterpretation(
                                category="EMI_LEAKAGE",
                                label=t("interp_emi_label", lang),
                                detail=t(
                                    "interp_emi_detail",
                                    lang,
                                    freq=raw_metrics.dominant_freq,
                                    db=raw_metrics.top_peaks[0][1] if raw_metrics.top_peaks else -100.0,
                                    hint=t("emi_hint_mid", lang),
                                ),
                                confidence=t("conf_low", lang),
                            )
                    else:
                        ctcss_last = None
                        ctcss_streak = 0

                    metrics = raw_metrics
                    session_stats.update(metrics)

                    if decode_pulses:
                        morse_history.append(mono_block)
                        if session_stats.total_blocks % 2 == 0:
                            ir_window = np.concatenate(list(morse_history)[-2:])
                            for frame in decode_ir_pulses(ir_window, active_sr):
                                fmt = frame.format_short()
                                if not session_stats.ir_history or session_stats.ir_history[-1] != fmt:
                                    session_stats.ir_history.append(fmt)
                                    if len(session_stats.ir_history) > 8:
                                        session_stats.ir_history = session_stats.ir_history[-8:]
                        if session_stats.total_blocks % 10 == 0 and len(morse_history) >= 6:
                            m_txt, _ = decode_morse_audio(np.concatenate(morse_history), active_sr)
                            if m_txt:
                                session_stats.morse_text = m_txt[-40:]

                    dsp_times_ms.append((time.perf_counter() - t0) * 1000.0)
                    if logger_ctx is not None:
                        logger_ctx.write(metrics)

                    now = time.monotonic()
                    if (now - last_render) >= render_interval:
                        live.update(view(), refresh=True)
                        last_render = now

                live.update(view(), refresh=True)
            if duration_sec is not None:
                console.print(f"[yellow]{t('duration_done', lang)}[/yellow]")
        finally:
            if live is not None:
                live.stop()
            if logger_ctx is not None:
                logger_ctx.__exit__(None, None, None)
    except KeyboardInterrupt:
        console.print(f"\n[yellow]{t('monitor_stopped', lang)}[/yellow]")
    except Exception as exc:
        console.print(f"\n[bold red]{t('stream_error', lang)}[/bold red] {exc}")
        return None

    session_stats.dropped_blocks += pending_drops
    if dsp_times_ms:
        p50 = float(np.percentile(dsp_times_ms, 50))
        p95 = float(np.percentile(dsp_times_ms, 95))
        console.print(
            f"[dim]{t('monitor_summary', lang, blocks=session_stats.total_blocks, dropped=session_stats.dropped_blocks, p50=p50, p95=p95)}[/dim]"
        )
    if log_path is not None:
        console.print(f"[green]{t('log_saved', lang)}[/green] {log_path}")
        console.print(f"[dim]{t('run_audit_hint', lang, path=log_path)}[/dim]")
    return metrics, session_stats, dev_name, active_sr


def render_wav_analysis_report(report: WavAnalysisReport, lang: str = "en") -> None:
    """Render a localized Rich summary of an offline WAV analysis."""
    info = Text()
    info.append(t("wav_file", lang) + f"{report.path}\n", style="cyan")
    info.append(
        t("wav_format", lang)
        + t(
            "wav_format_val",
            lang,
            sr=report.sample_rate,
            ch=report.channels,
            dur=report.duration_sec,
            blocks=report.total_blocks,
        )
        + "\n",
        style="white",
    )
    info.append(
        t("audit_level", lang)
        + f"min {report.dbfs_min} | avg {report.dbfs_avg} | max {report.dbfs_max}\n",
        style="yellow",
    )
    info.append(t("audit_peak", lang) + f"{report.peak_max}\n", style="white")
    info.append(
        t("audit_hum", lang, mains=report.mains_freq)
        + f"{report.hum_hits}/{report.total_blocks} "
        f"({report.hum_rate_pct}%) | Max: {report.hum_max_db} dBFS\n",
        style="bold green" if report.hum_hits > 0 else "dim",
    )
    if report.dtmf_sequence:
        info.append(t("audit_dtmf", lang) + f"{report.dtmf_sequence}\n", style="bold magenta")
    if report.ctcss_tones:
        tones = ", ".join(f"{hz} Hz ({cnt}x)" for hz, cnt in report.ctcss_tones)
        info.append(t("audit_ctcss", lang) + f"{tones}\n", style="bold blue")
    if report.morse_text:
        info.append(
            t("wav_morse", lang) + f"{report.morse_text} (@ {report.morse_carrier_hz:.1f} Hz)\n",
            style="bold cyan",
        )
    if report.ir_frames:
        ir_str = ", ".join(f.format_short() for f in report.ir_frames[:8])
        if len(report.ir_frames) > 8:
            ir_str += f" (+{len(report.ir_frames) - 8} more)"
        info.append(t("wav_ir", lang) + f"{ir_str}\n", style="bold green")

    console.print(Panel(info, title=t("wav_title", lang), border_style="blue"))

    if report.total_blocks > 0:
        cat_table = Table(title=t("audit_cat_title", lang))
        cat_table.add_column(t("col_category", lang), style="bold cyan")
        cat_table.add_column(t("col_blocks", lang), justify="right")
        cat_table.add_column(t("col_pct", lang), justify="right", style="green")
        for cat, count in report.categories.items():
            pct = (count / report.total_blocks) * 100.0
            cat_table.add_row(cat, str(count), f"{pct:.1f}%")
        console.print(cat_table)

        freq_table = Table(title=t("audit_freq_title", lang))
        freq_table.add_column(t("col_freq_approx", lang), justify="right", style="bold yellow")
        freq_table.add_column(t("col_hits", lang), justify="right")
        for freq_hz, cnt in report.top_dominant_freqs_hz:
            freq_table.add_row(f"{freq_hz} Hz", str(cnt))
        console.print(freq_table)


def _prompt_device_choice(devices: list[AudioInputDevice], lang: str = "en") -> Optional[int]:
    if not devices:
        console.print(f"[bold red]{t('invalid_device', lang)}[/bold red]")
        return None
    default_dev = next((d.index for d in devices if d.is_default), devices[0].index)
    valid_ids = {d.index for d in devices}
    while True:
        chosen = IntPrompt.ask(t("prompt_device_id", lang), default=default_dev)
        if chosen in valid_ids:
            return chosen
        console.print(f"[red]{t('invalid_device_id', lang, id=chosen)}[/red]")


def interactive_menu(lang: str = "en") -> None:
    """Interactive menu when capture-hertz is launched without subcommands."""
    current_lang = lang
    print_safety_banner(current_lang)
    devices = list_input_devices(probe_rates=True)
    render_hardware_report(devices, lang=current_lang)

    selected_device: Optional[int] = next((d.index for d in devices if d.is_default), None)
    if selected_device is None and devices:
        selected_device = devices[0].index

    while True:
        console.print(f"\n[bold cyan]{t('menu_title', current_lang)}[/bold cyan]")
        console.print(t("menu_1", current_lang))
        console.print(t("menu_2", current_lang, dev=selected_device))
        console.print(t("menu_3", current_lang))
        console.print(t("menu_4", current_lang))
        console.print(t("menu_5", current_lang))
        console.print(t("menu_6", current_lang))
        console.print(t("menu_0", current_lang))

        choice = Prompt.ask(
            t("menu_prompt", current_lang),
            choices=["0", "1", "2", "3", "4", "5", "6"],
            default="3",
        )
        if choice == "0":
            break
        elif choice == "1":
            devices = list_input_devices(probe_rates=True)
            render_hardware_report(devices, lang=current_lang)
        elif choice == "2":
            selected_device = _prompt_device_choice(devices, lang=current_lang)
        elif choice == "3":
            sr = IntPrompt.ask(t("prompt_samplerate", current_lang), default=48000)
            mains = int(Prompt.ask(t("prompt_mains", current_lang), choices=["50", "60"], default="50"))
            run_monitor(
                device_index=selected_device,
                sample_rate=sr,
                mains_freq=mains,
                lang=current_lang,
            )
        elif choice == "4":
            dur = FloatPrompt.ask(t("prompt_duration", current_lang), default=5.0)
            sr = resolve_sample_rate(
                selected_device,
                IntPrompt.ask(t("prompt_samplerate", current_lang), default=48000),
            )
            out = default_recording_path().resolve()
            console.print(
                f"[cyan]{t('recording_msg', current_lang, dur=dur, sr=sr, out=out)}[/cyan]"
            )
            try:
                saved = record_wav(out, duration_sec=dur, sample_rate=sr, device=selected_device)
                console.print(f"[bold green]{t('recording_done', current_lang)}[/bold green] {saved}")
            except Exception as exc:
                console.print(f"[bold red]{t('recording_err', current_lang)}[/bold red] {exc}")
        elif choice == "5":
            wav_str = Prompt.ask(t("prompt_wav_path", current_lang)).strip()
            wav_p = Path(wav_str)
            if not wav_p.is_file():
                console.print(f"[red]{t('wav_missing', current_lang, path=wav_str)}[/red]")
            else:
                mains = int(Prompt.ask(t("prompt_mains", current_lang), choices=["50", "60"], default="50"))
                report = analyze_wav_file(wav_p, mains_freq=mains, lang=current_lang)
                render_wav_analysis_report(report, lang=current_lang)
        elif choice == "6":
            current_lang = "id" if current_lang == "en" else "en"
            print_safety_banner(current_lang)


@click.group(invoke_without_command=True)
@click.option(
    "--lang",
    "-l",
    type=click.Choice(SUPPORTED_LANGS, case_sensitive=False),
    default="en",
    envvar="CAPTURE_HERTZ_LANG",
    show_default=True,
    help="UI language: 'en' (English) or 'id' (Bahasa Indonesia).",
)
@click.version_option(version=__version__, prog_name="capture-hertz")
@click.pass_context
def main(ctx: click.Context, lang: str) -> None:
    """3.5mm audio jack low-frequency signal detector & monitor (EN / ID)."""
    ctx.ensure_object(dict)
    ctx.obj["lang"] = lang.lower()
    if ctx.invoked_subcommand is None:
        interactive_menu(lang=ctx.obj["lang"])


@main.command()
@click.pass_context
def check(ctx: click.Context) -> None:
    """Check audio input devices, sample rates, and External vs Internal Mic status."""
    lang = ctx.obj["lang"]
    print_safety_banner(lang)
    devices = list_input_devices(probe_rates=True)
    render_hardware_report(devices, lang=lang)


@main.command()
@click.option("--device", "-d", type=int, default=None, help="Input device ID (see `capture-hertz check`).")
@click.option("--samplerate", "-r", type=int, default=48000, show_default=True, help="Sample rate in Hz.")
@click.option(
    "--blocksize",
    "-b",
    type=click.IntRange(2048, 32768),
    default=4096,
    show_default=True,
    help="FFT block size in samples (min 2048 to preserve DTMF row separation).",
)
@click.option(
    "--mains-freq",
    "-m",
    type=click.Choice(["50", "60"]),
    default="50",
    show_default=True,
    help="Regional AC mains frequency (50 Hz or 60 Hz).",
)
@click.option(
    "--hum-threshold",
    type=float,
    default=-55.0,
    show_default=True,
    help="Mains hum detection threshold (dBFS).",
)
@click.option(
    "--lf-window",
    type=click.FloatRange(1.0, 5.0),
    default=1.0,
    show_default=True,
    help="Rolling window (seconds, >= 1.0) for < 300 Hz analysis: mains hum, harmonics, CTCSS.",
)
@click.option(
    "--baseline",
    "baseline_sec",
    type=click.FloatRange(0.0, 15.0),
    is_flag=False,
    flag_value=2.0,
    default=0.0,
    help="Record ambient room baseline (default 2.0 s if flag passed) to highlight differential EMI spikes (>= 300 Hz).",
)
@click.option(
    "--decode-pulses/--no-decode-pulses",
    default=True,
    show_default=True,
    help="Enable live time-domain decoding of Morse (CW) and NEC/SIRC IR remote pulses.",
)
@click.option(
    "--duration",
    type=click.FloatRange(min=0.5),
    default=None,
    help="Stop automatically after this many seconds (default: run until Ctrl+C).",
)
@click.option(
    "--rpm",
    "rpm_ppr",
    type=click.IntRange(min=1),
    default=None,
    metavar="PULSES_PER_REV",
    help="Show RPM from the dominant frequency (tachometer probes). Value = pulses per revolution.",
)
@click.option(
    "--log",
    "enable_log",
    is_flag=True,
    default=False,
    help="Save real-time capture log to ./logs/ (JSONL format).",
)
@click.option(
    "--log-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Custom JSONL log file path.",
)
@click.pass_context
def monitor(
    ctx: click.Context,
    device: Optional[int],
    samplerate: int,
    blocksize: int,
    mains_freq: str,
    hum_threshold: float,
    lf_window: float,
    baseline_sec: float,
    decode_pulses: bool,
    duration: Optional[float],
    rpm_ppr: Optional[int],
    enable_log: bool,
    log_file: Optional[Path],
) -> None:
    """Run real-time FFT spectrum monitor, differential baseline EMI, DTMF, CTCSS, Morse & IR detector."""
    lang = ctx.obj["lang"]
    print_safety_banner(lang)
    resolved_log = log_file or (default_log_path() if enable_log else None)
    if resolved_log is not None:
        resolved_log = resolved_log.resolve()
    result = run_monitor(
        device_index=device,
        sample_rate=samplerate,
        block_size=blocksize,
        hum_threshold_db=hum_threshold,
        mains_freq=int(mains_freq),
        log_path=resolved_log,
        lang=lang,
        lf_window_sec=lf_window,
        duration_sec=duration,
        rpm_ppr=rpm_ppr,
        baseline_sec=baseline_sec,
        decode_pulses=decode_pulses,
    )
    if result is None:
        sys.exit(1)


@main.command()
@click.argument("wav_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--blocksize", "-b", type=click.IntRange(2048, 32768), default=4096, show_default=True, help="FFT block size (samples).")
@click.option(
    "--mains-freq",
    "-m",
    type=click.Choice(["50", "60"]),
    default="50",
    show_default=True,
    help="Regional AC mains frequency (50 Hz or 60 Hz).",
)
@click.option(
    "--hum-threshold",
    type=float,
    default=-55.0,
    show_default=True,
    help="Mains hum detection threshold (dBFS).",
)
@click.option(
    "--lf-window",
    type=click.FloatRange(1.0, 5.0),
    default=1.0,
    show_default=True,
    help="Rolling window (seconds, >= 1.0) for < 300 Hz analysis.",
)
@click.option(
    "--log-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Optional JSONL log output path for the analyzed WAV blocks.",
)
@click.pass_context
def analyze(
    ctx: click.Context,
    wav_file: Path,
    blocksize: int,
    mains_freq: str,
    hum_threshold: float,
    lf_window: float,
    log_file: Optional[Path],
) -> None:
    """Analyze an existing .wav file offline (FFT, 50/60 Hz, EMI, DTMF, CTCSS, Morse CW & IR)."""
    lang = ctx.obj["lang"]
    report = analyze_wav_file(
        wav_path=wav_file,
        block_size=blocksize,
        mains_freq=int(mains_freq),
        hum_threshold_db=hum_threshold,
        lf_window_sec=lf_window,
        lang=lang,
        log_path=log_file.resolve() if log_file is not None else None,
    )
    render_wav_analysis_report(report, lang=lang)


@main.command()
@click.argument("log_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.pass_context
def audit(ctx: click.Context, log_file: Path) -> None:
    """Audit and summarize a JSONL capture log file."""
    lang = ctx.obj["lang"]
    summary = summarize_log(log_file)
    if summary["total_blocks"] == 0:
        console.print(f"[yellow]{t('audit_empty', lang, path=log_file)}[/yellow]")
        return

    info = Text()
    info.append(t("audit_log_file", lang) + f"{summary['path']}\n", style="cyan")
    info.append(t("audit_total", lang) + f"{summary['total_blocks']}\n", style="white")
    info.append(t("audit_start", lang) + f"{summary['start_time']}\n", style="dim")
    info.append(t("audit_end", lang) + f"{summary['end_time']}\n", style="dim")
    info.append(
        t("audit_level", lang)
        + f"min {summary['dbfs_min']} | avg {summary['dbfs_avg']} | max {summary['dbfs_max']}\n",
        style="yellow",
    )
    info.append(t("audit_peak", lang) + f"{summary['peak_max']}\n", style="white")
    info.append(
        t("audit_hum", lang, mains=summary["mains_freq"])
        + f"{summary['hum_50hz_hits']}/{summary['total_blocks']} "
        f"({summary['hum_50hz_rate_pct']}%) | Max: {summary['hum_50hz_max_db']} dBFS\n",
        style="bold green" if summary["hum_50hz_hits"] > 0 else "dim",
    )
    if summary["dtmf_sequence"]:
        info.append(t("audit_dtmf", lang) + f"{summary['dtmf_sequence']}\n", style="bold magenta")
    if summary["ctcss_tones"]:
        tones = ", ".join(f"{hz} Hz ({cnt}x)" for hz, cnt in summary["ctcss_tones"])
        info.append(t("audit_ctcss", lang) + f"{tones}\n", style="bold blue")
    if summary.get("malformed_lines", 0) > 0:
        info.append(
            t("audit_malformed", lang, n=summary["malformed_lines"]) + "\n",
            style="bold yellow",
        )

    console.print(Panel(info, title=t("audit_title", lang), border_style="blue"))

    cat_table = Table(title=t("audit_cat_title", lang))
    cat_table.add_column(t("col_category", lang), style="bold cyan")
    cat_table.add_column(t("col_blocks", lang), justify="right")
    cat_table.add_column(t("col_pct", lang), justify="right", style="green")
    total = summary["total_blocks"]
    for cat, count in summary["categories"].items():
        pct = (count / total) * 100.0
        cat_table.add_row(cat, str(count), f"{pct:.1f}%")
    console.print(cat_table)

    freq_table = Table(title=t("audit_freq_title", lang))
    freq_table.add_column(t("col_freq_approx", lang), justify="right", style="bold yellow")
    freq_table.add_column(t("col_hits", lang), justify="right")
    for freq_hz, cnt in summary["top_dominant_freqs_hz"]:
        freq_table.add_row(f"{freq_hz} Hz", str(cnt))
    console.print(freq_table)


@main.command()
@click.option("--device", "-d", type=int, default=None, help="Input device ID.")
@click.option("--samplerate", "-r", type=int, default=48000, show_default=True, help="Sample rate in Hz.")
@click.option("--duration", "-t", type=click.FloatRange(min=0.1), default=5.0, show_default=True, help="Recording duration in seconds.")
@click.option("--output", "-o", type=click.Path(dir_okay=False, path_type=Path), default=None, help="Output WAV file path.")
@click.pass_context
def record(
    ctx: click.Context,
    device: Optional[int],
    samplerate: int,
    duration: float,
    output: Optional[Path],
) -> None:
    """Record an audio signal sample to a .wav file for external analysis."""
    lang = ctx.obj["lang"]
    print_safety_banner(lang)
    out_path = (output or default_recording_path()).resolve()
    active_sr = resolve_sample_rate(device, samplerate)
    console.print(f"[cyan]{t('recording_msg', lang, dur=duration, sr=active_sr, out=out_path)}[/cyan]")
    try:
        saved = record_wav(out_path, duration_sec=duration, sample_rate=active_sr, device=device)
        console.print(f"[bold green]{t('recording_done', lang)}[/bold green] {saved}")
    except Exception as exc:
        console.print(f"[bold red]{t('recording_err', lang)}[/bold red] {exc}")
        sys.exit(1)


def render_probe_results(results: list[ToneProbeResult], lang: str = "en") -> None:
    """Render a localized Rich table of active lock-in stimulus-response measurements."""
    table = Table(title=t("probe_title", lang))
    table.add_column(t("col_freq", lang), justify="right", style="bold cyan")
    table.add_column(t("col_tx_db", lang), justify="right")
    table.add_column(t("col_rx_db", lang), justify="right", style="yellow")
    table.add_column(t("col_gain_db", lang), justify="right", style="bold green")
    table.add_column(t("col_phase", lang), justify="right", style="magenta")
    table.add_column(t("col_snr", lang), justify="right", style="cyan")

    for res in results:
        table.add_row(
            f"{res.freq_hz:.1f} Hz",
            f"{res.tx_dbfs:.1f}",
            f"{res.rx_dbfs:.1f}",
            f"{res.gain_db:+.1f} dB",
            f"{res.phase_deg:+.1f}°",
            f"{res.snr_db:+.1f} dB",
        )
    console.print(table)
    console.print(f"[dim]{t('probe_phase_note', lang)}[/dim]")


@main.command()
@click.option("--in-device", "-d", type=int, default=None, help="Input (Mic) device ID.")
@click.option("--out-device", type=int, default=None, help="Output (Headphone/Speaker) device ID.")
@click.option("--samplerate", "-r", type=int, default=48000, show_default=True, help="Sample rate in Hz.")
@click.option(
    "--freq",
    "-f",
    type=click.FloatRange(20.0, 20000.0),
    default=226.0,
    show_default=True,
    help="Single stimulus tone frequency in Hz (e.g. 226 Hz acoustic probe or 1000 Hz divider check).",
)
@click.option(
    "--sweep",
    type=str,
    default=None,
    help="Comma-separated list of frequencies in Hz (e.g. '100,226,500,1000,2000,4000').",
)
@click.option(
    "--duration",
    "-t",
    type=click.FloatRange(0.2, 5.0),
    default=0.5,
    show_default=True,
    help="Stimulus duration per frequency in seconds.",
)
@click.option(
    "--amp",
    type=click.FloatRange(0.05, 0.9),
    default=0.4,
    show_default=True,
    help="Output stimulus amplitude (0.05 - 0.90).",
)
@click.pass_context
def probe(
    ctx: click.Context,
    in_device: Optional[int],
    out_device: Optional[int],
    samplerate: int,
    freq: float,
    sweep: Optional[str],
    duration: float,
    amp: float,
) -> None:
    """Active full-duplex TRRS lock-in stimulus-response test (loopback & acoustic probe)."""
    lang = ctx.obj["lang"]
    print_safety_banner(lang)
    if sweep:
        try:
            freqs = [float(x.strip()) for x in sweep.split(",") if x.strip()]
            freqs = [f for f in freqs if 20.0 <= f <= 20000.0]
        except ValueError:
            freqs = [freq]
        if not freqs:
            freqs = [freq]
    else:
        freqs = [freq]

    active_sr = resolve_sample_rate(in_device, samplerate)
    freqs_str = ", ".join(f"{f:g}" for f in freqs)
    console.print(f"[cyan]{t('probe_running', lang, freqs=freqs_str, sr=active_sr)}[/cyan]")
    try:
        results = run_active_probe(
            freqs_hz=freqs,
            duration_per_tone=duration,
            tx_amp=amp,
            sample_rate=active_sr,
            in_device=in_device,
            out_device=out_device,
        )
        render_probe_results(results, lang=lang)
    except Exception as exc:
        console.print(f"[bold red]{t('probe_err', lang)}[/bold red] {exc}")
        sys.exit(1)
