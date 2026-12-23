"""Local energy-based VAD, startup noise calibration, 900 ms silence detection, and 15 s / 0.5 s windowing."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

SAMPLE_RATE = 16000
BYTES_PER_SAMPLE = 2
WINDOW_SECONDS = 15.0
OVERLAP_SECONDS = 0.5
SILENCE_END_MS = 900
CHUNK_MS = 100


def pcm16_rms(pcm16_bytes: bytes) -> float:
    """Compute normalized RMS energy [0, 1] for mono 16-bit signed little-endian PCM."""
    n = len(pcm16_bytes) // 2
    if n == 0:
        return 0.0
    samples = struct.unpack(f"<{n}h", pcm16_bytes[: n * 2])
    mean_sq = sum(s * s for s in samples) / n
    return math.sqrt(mean_sq) / 32768.0


@dataclass
class EnergyVAD:
    """Simple deterministic VAD calibrated from initial ambient noise chunks."""

    noise_floor: float = 0.01
    calibrated: bool = False
    calibration_samples: list[float] = field(default_factory=list)
    silence_ms: int = 0
    speech_detected: bool = False

    def observe(self, rms: float, *, chunk_ms: int = CHUNK_MS) -> dict[str, bool | float | int]:
        if not self.calibrated:
            self.calibration_samples.append(rms)
            if len(self.calibration_samples) >= 3:
                self.noise_floor = max(0.005, sum(self.calibration_samples) / len(self.calibration_samples))
                self.calibrated = True
        threshold = max(0.018, self.noise_floor * 2.5)
        is_speech = rms >= threshold
        if is_speech:
            self.speech_detected = True
            self.silence_ms = 0
        elif self.speech_detected:
            self.silence_ms += chunk_ms
        return {
            "is_speech": is_speech,
            "rms": round(rms, 5),
            "threshold": round(threshold, 5),
            "silence_ms": self.silence_ms,
            "suggest_end_turn": self.speech_detected and self.silence_ms >= SILENCE_END_MS,
        }


def split_overlapping_windows(
    pcm16: bytes,
    *,
    sample_rate: int = SAMPLE_RATE,
    window_s: float = WINDOW_SECONDS,
    overlap_s: float = OVERLAP_SECONDS,
) -> list[bytes]:
    """Slice long PCM16 speech into 15-second windows with 0.5-second overlap."""
    bps = sample_rate * BYTES_PER_SAMPLE
    win_bytes = int(window_s * bps)
    step_bytes = int((window_s - overlap_s) * bps)
    if step_bytes <= 0:
        raise ValueError("overlap must be smaller than window duration")
    if len(pcm16) <= win_bytes:
        return [pcm16] if pcm16 else []
    windows: list[bytes] = []
    pos = 0
    while pos < len(pcm16):
        windows.append(pcm16[pos : pos + win_bytes])
        if pos + win_bytes >= len(pcm16):
            break
        pos += step_bytes
    return windows


def deduplicate_overlap_text(segments: list[str]) -> str:
    """Remove repeated words at boundaries between overlapping ASR window transcripts."""
    if not segments:
        return ""
    merged = segments[0].strip().split()
    for seg in segments[1:]:
        words = seg.strip().split()
        max_k = min(8, len(merged), len(words))
        overlap = 0
        for k in range(max_k, 0, -1):
            if [w.lower() for w in merged[-k:]] == [w.lower() for w in words[:k]]:
                overlap = k
                break
        merged.extend(words[overlap:])
    return " ".join(merged)
