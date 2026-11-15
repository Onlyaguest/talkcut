"""渲染 mp4：按 video-use 的硬规矩来——逐段抽取再无损拼接、每个剪点 30ms 淡入淡出、字幕最后烧。

预览（默认）用低清代理文件，快；--full 用原素材出全清。
正式交片建议在剪映里导出（她的字幕样式、调色都在剪映里）；这里出的是 AI 自检和快速分享用的版本。
"""
from __future__ import annotations

import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import media
from .project import Project
from .timeline import Cut


def _camera_file(proj: Project, cam: str, full: bool) -> Path:
    c = proj.config()["cameras"][cam]
    if not full:
        p = proj.proxy_dir / proxy_name(c)
        if p.exists():
            return p
    return Path(c["file"])


def _zoom(c: dict) -> str:
    """虚拟近景的裁切：以 (cx, cy) 为中心裁出 1/zoom 的画面。"""
    z = float(c.get("zoom") or 1.0)
    if z <= 1.0:
        return ""
    cx, cy = float(c["cx"]), float(c["cy"])
    return (f"crop=w=iw/{z}:h=ih/{z}:x='max(0,min(iw-iw/{z},iw*{cx}-iw/{z}/2))'"
            f":y='max(0,min(ih-ih/{z},ih*{cy}-ih/{z}/2))',")


def proxy_name(c: dict) -> str:
    import hashlib

    return hashlib.sha1(c["file"].encode("utf-8")).hexdigest()[:10] + ".mp4"


def ensure_proxies(proj: Project) -> None:
    cfg = proj.config()
    for cam, c in cfg["cameras"].items():
        dst = proj.proxy_dir / proxy_name(c)
        if dst.exists():
            continue
        print(f"· 生成 {Path(c['file']).name} 的 720p 代理文件（只做一次，90 分钟素材大约 5–15 分钟）…")
        media.make_proxy(c["file"], dst)


def render(proj: Project, cut: Cut, out: Path, *, full: bool = False, srt: Path | None = None,
           workers: int = 4) -> Path:
    from .export import master_audio_for_draft

    cfg = proj.config()
    W, H = (int(cfg["canvas"]["width"]), int(cfg["canvas"]["height"])) if full else (1280, 720)
    if not full:
        H = 720
        W = int(round(cfg["canvas"]["width"] * 720 / cfg["canvas"]["height"] / 2)) * 2
    fps = cut.fps
    tmp = Path(tempfile.mkdtemp(prefix="talkcut_render_"))
    try:
        # 1) 画面：每个镜头小段单独抽（精确到帧）
        def vjob(i_at):
            i, at = i_at
            c = cfg["cameras"][at.camera]
            n = max(1, round((at.out_e - at.out_s) * fps))
            dst = tmp / f"v{i:05d}.mp4"
            media.run(["-ss", f"{at.src_s + float(c.get('offset', 0)):.4f}", "-i", str(_camera_file(proj, at.camera, full)),
                       "-an", "-vf", _zoom(c) + f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,fps={fps},setsar=1",
                       "-frames:v", str(n), "-c:v", "libx264", "-preset", "veryfast" if not full else "medium",
                       "-crf", "24" if not full else "18", "-pix_fmt", "yuv420p", "-video_track_timescale", "90000", str(dst)])
            return dst

        with ThreadPoolExecutor(workers) as ex:
            vparts = list(ex.map(vjob, enumerate(cut.atoms)))

        # 2) 声音：每个音频片段单独抽，两头 30ms 淡入淡出
        master = master_audio_for_draft(proj)

        def ajob(i_pc):
            i, pc = i_pc
            d = pc.out_e - pc.out_s
            dst = tmp / f"a{i:05d}.wav"
            f = min(0.03, d / 4)
            media.run(["-ss", f"{pc.src_s:.4f}", "-i", str(master), "-t", f"{d:.4f}",
                       "-af", f"apad,atrim=0:{d:.4f},afade=t=in:st=0:d={f:.3f},afade=t=out:st={d - f:.4f}:d={f:.3f}",
                       "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(dst)])
            return dst

        with ThreadPoolExecutor(workers) as ex:
            aparts = list(ex.map(ajob, enumerate(cut.pieces)))

        def concat(parts, dst, extra):
            lst = dst.with_suffix(".txt")
            lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
            media.run(["-f", "concat", "-safe", "0", "-i", str(lst)] + extra + [str(dst)])
            return dst

        v = concat(vparts, tmp / "video.mp4", ["-c", "copy"])
        a = concat(aparts, tmp / "audio.wav", ["-c", "copy"])

        # 3) 合成；要烧字幕的话字幕放最后
        out.parent.mkdir(parents=True, exist_ok=True)
        args = ["-i", str(v), "-i", str(a), "-map", "0:v", "-map", "1:a"]
        if srt:
            s = str(srt).replace("\\", "/").replace(":", "\\:")
            args += ["-vf", f"subtitles='{s}':force_style='FontSize=18,Outline=2,MarginV=40'",
                     "-c:v", "libx264", "-preset", "veryfast", "-crf", "22"]
        else:
            args += ["-c:v", "copy"]
        args += ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest", str(out)]
        media.run(args)
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
