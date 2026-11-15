"""ffmpeg / ffprobe 的薄封装。所有对 ffmpeg 的调用都走这里，方便统一找可执行文件。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path


class MediaError(RuntimeError):
    pass


@lru_cache(maxsize=None)
def ffmpeg_bin() -> tuple[str, str]:
    """返回 (ffmpeg, ffprobe)。顺序：环境变量 → 安装时下载的固定版本（static-ffmpeg，ffmpeg 8.0）→ 电脑上已有的。

    优先用固定版本，保证 Mac / Windows / 我们这边测的是同一个 ffmpeg。
    """
    ff = os.environ.get("TALKCUT_FFMPEG")
    fp = os.environ.get("TALKCUT_FFPROBE")
    if ff and fp:
        return ff, fp
    err = None
    try:
        from static_ffmpeg import run as _sf  # type: ignore

        ff, fp = _sf.get_or_fetch_platform_executables_else_raise()
        if ff and fp and os.path.exists(ff) and os.path.exists(fp):
            return ff, fp
    except Exception as e:  # 网络不通等：退回电脑上已有的
        err = e
    ff, fp = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if ff and fp:
        return ff, fp
    raise MediaError(f"找不到 ffmpeg，自动下载也失败了：{err}。请开着梯子重新运行安装脚本。")


def run(args: list[str], *, quiet: bool = True) -> subprocess.CompletedProcess:
    ff, _ = ffmpeg_bin()
    cmd = [ff, "-nostdin", "-hide_banner", "-y"] + (["-loglevel", "error"] if quiet else []) + args
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise MediaError("ffmpeg 失败：\n" + " ".join(cmd) + "\n" + p.stderr[-2000:])
    return p


def probe(path: str | Path) -> dict:
    _, fp = ffmpeg_bin()
    p = subprocess.run(
        [fp, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if p.returncode != 0:
        raise MediaError(f"读不了这个文件：{path}\n{p.stderr[-500:]}")
    return json.loads(p.stdout)


def info(path: str | Path) -> dict:
    """时长、宽高、帧率、有没有声音。"""
    d = probe(path)
    v = next((s for s in d["streams"] if s.get("codec_type") == "video" and s.get("disposition", {}).get("attached_pic", 0) == 0), None)
    a = next((s for s in d["streams"] if s.get("codec_type") == "audio"), None)
    fps = None
    if v:
        num, _, den = (v.get("avg_frame_rate") or v.get("r_frame_rate") or "0/1").partition("/")
        try:
            fps = float(num) / float(den or 1)
        except ZeroDivisionError:
            fps = None
    return {
        "duration": float(d["format"].get("duration") or 0),
        "width": int(v["width"]) if v else None,
        "height": int(v["height"]) if v else None,
        "fps": fps,
        "has_video": v is not None,
        "has_audio": a is not None,
        "audio_channels": int(a.get("channels", 0)) if a else 0,
        "audio_rate": int(a.get("sample_rate", 0)) if a else 0,
    }


def extract_audio(src: str | Path, dst: str | Path, *, rate: int = 16000, channels: int = 1,
                  start: float | None = None, duration: float | None = None) -> Path:
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    args: list[str] = []
    if start is not None:
        args += ["-ss", f"{start:.3f}"]
    args += ["-i", str(src)]
    if duration is not None:
        args += ["-t", f"{duration:.3f}"]
    args += ["-vn", "-ac", str(channels), "-ar", str(rate), "-c:a", "pcm_s16le", str(dst)]
    run(args)
    return dst


def make_proxy(src: str | Path, dst: str | Path, height: int = 720) -> Path:
    """低清代理：给 AI 预览、出小样用。每秒一个关键帧，跳着看很快。"""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    run([
        "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?",
        "-vf", f"scale=-2:{height}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
        "-g", "30", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", str(dst),
    ])
    return dst
