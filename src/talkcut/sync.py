"""多机位按声音对齐：每个机位自带的环境声和主音轨做互相关，算出时间偏移。

偏移的意思：机位时间 = 主音轨时间 + offset（秒）。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from . import media


def _load(path: str | Path, rate: int, start: float, dur: float) -> np.ndarray:
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        wav = Path(td) / "a.wav"
        media.extract_audio(path, wav, rate=rate, channels=1, start=start, duration=dur)
        import wave

        with wave.open(str(wav)) as w:
            x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
    return x / 32768.0


def _xcorr_lag(a: np.ndarray, b: np.ndarray) -> tuple[int, float]:
    """返回 lag：b[k] ≈ a[k + lag]。以及一个置信度（峰值 / 次高峰）。"""
    n = 1
    while n < len(a) + len(b):
        n <<= 1
    A = np.fft.rfft(a - a.mean(), n)
    B = np.fft.rfft(b - b.mean(), n)
    c = np.fft.irfft(A * np.conj(B), n)
    c = np.concatenate([c[-(len(b) - 1):], c[:len(a)]])
    lags = np.arange(-(len(b) - 1), len(a))
    k = int(np.argmax(np.abs(c)))
    peak = abs(c[k])
    mask = np.abs(lags - lags[k]) > 50
    second = np.max(np.abs(c[mask])) if mask.any() else 1e-9
    return int(lags[k]), float(peak / (second + 1e-9))


def find_offset(master: str | Path, camera: str | Path, *, window: float = 600.0) -> tuple[float, float]:
    """粗对齐用 200Hz 能量包络（快、抗噪），细对齐用 8kHz 原始波形。"""
    rate = 8000
    m = _load(master, rate, 0, window)
    c = _load(camera, rate, 0, window)

    def env(x):
        hop = rate // 200
        x = np.abs(x[: len(x) // hop * hop]).reshape(-1, hop).mean(axis=1)
        return np.log1p(50 * x)

    lag_env, conf = _xcorr_lag(env(c), env(m))   # m[k] ≈ c[k + lag]
    coarse = lag_env / 200.0                      # 秒：主音轨时刻 t 对应机位 t + coarse
    # 细对齐：取主音轨中间 30 秒，在机位 ±0.1 秒里找
    t0 = min(60.0, max(0.0, len(m) / rate / 2 - 15))
    seg = m[int(t0 * rate): int((t0 + 30) * rate)]
    c0 = t0 + coarse - 0.1
    if c0 < 0 or len(seg) < rate:
        return round(coarse, 3), conf
    cwin = _load(camera, rate, c0, 30.2)
    lag, _ = _xcorr_lag(cwin, seg)
    fine = c0 + lag / rate - t0
    return round(fine, 4), conf
