"""Structured JSONL logging and resilient audit summary for captured signal metrics."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from typing import Any, Optional

from capture_hertz import __version__
from capture_hertz.analyzer import SignalMetrics


def default_log_path(output_dir: Path | str = "logs") -> Path:
    """Generate a timestamped JSONL log path inside output_dir."""
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return directory / f"capture_{stamp}.jsonl"


def metrics_to_record(
    metrics: SignalMetrics,
    timestamp: Optional[str] = None,
    sample_rate: Optional[int] = None,
    device_name: Optional[str] = None,
    block_index: Optional[int] = None,
) -> dict[str, Any]:
    """Convert SignalMetrics into a self-describing JSON-serializable log record."""
    ts = timestamp or datetime.now().astimezone().isoformat(timespec="milliseconds")
    record: dict[str, Any] = {
        "timestamp": ts,
        "version": __version__,
        "mains_freq": metrics.mains_freq,
        "rms": round(metrics.rms, 6),
        "dbfs": round(metrics.dbfs, 2),
        "peak": round(metrics.peak, 6),
        "dominant_freq": round(metrics.dominant_freq, 2),
        "mains_hum_detected": metrics.hum_50hz_detected,
        "mains_hum_db": round(metrics.hum_50hz_db, 2),
        # Kept for backward compatibility with older log files
        "hum_50hz_detected": metrics.hum_50hz_detected,
        "hum_50hz_db": round(metrics.hum_50hz_db, 2),
        "harmonics_db": {str(k): round(v, 2) for k, v in metrics.harmonics_db.items()},
        "top_peaks": [[round(f, 2), round(db, 2)] for f, db in metrics.top_peaks],
        "category": metrics.interpretation.category,
        "label": metrics.interpretation.label,
        "confidence": metrics.interpretation.confidence,
        "dtmf_char": metrics.interpretation.dtmf_char,
        "ctcss_hz": metrics.interpretation.ctcss_hz,
        "detail": metrics.interpretation.detail,
    }
    if sample_rate is not None:
        record["sample_rate"] = sample_rate
    if device_name is not None:
        record["device"] = device_name
    if block_index is not None:
        record["block_index"] = block_index
    return record


class CaptureLogger:
    """Context-managed JSONL writer with batched flushing to avoid slow-media stalls."""

    def __init__(
        self,
        log_path: Path | str,
        sample_rate: Optional[int] = None,
        device_name: Optional[str] = None,
        flush_every: int = 8,
    ) -> None:
        self.path = Path(log_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.sample_rate = sample_rate
        self.device_name = device_name
        self.flush_every = max(1, flush_every)
        self._block_index = 0
        self._file = None

    def __enter__(self) -> "CaptureLogger":
        self._file = self.path.open("a", encoding="utf-8")
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        if self._file is not None:
            self._file.flush()
            self._file.close()
            self._file = None

    def write(self, metrics: SignalMetrics) -> None:
        """Append one SignalMetrics record as a JSON line."""
        if self._file is None:
            raise RuntimeError("CaptureLogger must be used inside a `with` block.")
        self._block_index += 1
        record = metrics_to_record(
            metrics,
            sample_rate=self.sample_rate,
            device_name=self.device_name,
            block_index=self._block_index,
        )
        self._file.write(json.dumps(record, ensure_ascii=False) + "\n")
        if self._block_index % self.flush_every == 0:
            self._file.flush()


def summarize_log(log_path: Path | str) -> dict[str, Any]:
    """Read a JSONL capture log, safely skipping malformed lines, and compute an audit summary."""
    path = Path(log_path)
    records: list[dict[str, Any]] = []
    malformed_lines = 0
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError:
                malformed_lines += 1
                continue
            if isinstance(obj, dict) and "dbfs" in obj:
                records.append(obj)
            else:
                malformed_lines += 1

    if not records:
        return {
            "path": str(path),
            "total_blocks": 0,
            "mains_freq": 50,
            "malformed_lines": malformed_lines,
            "categories": {},
            "ctcss_tones": [],
        }

    mains_freq = int(records[0].get("mains_freq", 50))
    dbfs_vals = [float(r["dbfs"]) for r in records]
    peak_vals = [float(r.get("peak", 0.0)) for r in records]
    hum_hits = sum(
        1 for r in records if r.get("mains_hum_detected", r.get("hum_50hz_detected"))
    )
    hum_dbs = [float(r.get("mains_hum_db", r.get("hum_50hz_db", -100.0))) for r in records]
    categories = Counter(str(r.get("category", "UNKNOWN")) for r in records)

    freq_counts = Counter(round(float(r.get("dominant_freq", 0.0))) for r in records)
    dtmf_chars: list[str] = []
    for r in records:
        ch = r.get("dtmf_char")
        if ch and (not dtmf_chars or dtmf_chars[-1] != str(ch)):
            dtmf_chars.append(str(ch))

    ctcss_counts = Counter(
        float(r["ctcss_hz"]) for r in records if r.get("ctcss_hz") is not None
    )

    return {
        "path": str(path),
        "total_blocks": len(records),
        "malformed_lines": malformed_lines,
        "mains_freq": mains_freq,
        "start_time": records[0].get("timestamp"),
        "end_time": records[-1].get("timestamp"),
        "dbfs_min": round(min(dbfs_vals), 2),
        "dbfs_max": round(max(dbfs_vals), 2),
        "dbfs_avg": round(sum(dbfs_vals) / len(dbfs_vals), 2),
        "peak_max": round(max(peak_vals), 6),
        "hum_50hz_hits": hum_hits,
        "hum_50hz_rate_pct": round((hum_hits / len(records)) * 100.0, 1),
        "hum_50hz_max_db": round(max(hum_dbs), 2),
        "categories": dict(categories.most_common()),
        "top_dominant_freqs_hz": freq_counts.most_common(5),
        "dtmf_sequence": "".join(dtmf_chars),
        "ctcss_tones": ctcss_counts.most_common(5),
    }
