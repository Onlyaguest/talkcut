"""渲染 mp4：按 video-use 的硬规矩来——逐段抽取再无损拼接、每个剪点 30ms 淡入淡出、字幕最后烧。

预览（默认）用低清代理文件，快；--full 用原素材出全清。
正式交片建议在剪映里导出（用户的字幕样式、调色都在剪映里）；这里出的是 AI 自检和快速分享用的版本。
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


def _ass_time(t: float) -> str:
    cs = int(round(max(0.0, t) * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _ass_color(hexc: str | None, alpha: int = 0) -> str:
    c = (hexc or "#FFFFFF").lstrip("#")
    return f"&H{alpha:02X}{c[4:6]}{c[2:4]}{c[0:2]}".upper()


def _ass_font() -> str:
    import sys

    return {"darwin": "PingFang SC", "win32": "Microsoft YaHei"}.get(sys.platform, "Noto Sans CJK SC")


def overlay_ass(cut: Cut, fxl: list[dict], W: int, H: int, dst: Path,
                caps: list[tuple[float, float, str]] | None = None) -> tuple[Path, int]:
    """预览用：把标题 / 人名条 / 金句 / 章节（和可选的字幕）画成一份 ASS，位置、大小照剪映草稿的预设折算。
    样式只是近似（剪映的花字、动画、字体以剪映里为准），用来在预览里看「什么时候出什么字、压没压脸」。"""
    from . import fx as FX

    k = H / 1080 * 7          # 剪映字号 1 ≈ 1080p 下 7 像素
    font = _ass_font()
    lines = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0", "",
             "[V4+ Styles]",
             "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
             "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding"]
    ss = next((f for f in fxl if f["kind"] == "subtitle_style"), {}) or {}
    sub_size = float(ss.get("size") or FX.SUB_SIZE) * k
    sy = float(ss["y"]) if ss.get("y") is not None else -0.8
    margin = max(10, round(H - H / 2 * (1 - sy) - sub_size / 2))   # 字幕底边离画面底边多远
    # 粗体 + 粗描边 + 一点投影：压在白衣服、白墙上也看得清（11-24）
    lines.append(f"Style: Sub,{font},{sub_size:.0f},{_ass_color(ss.get('color'))},&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,"
                 f"{max(2, round(H / 240))},1,2,20,20,{margin},1")
    for name, p in FX.TEXT_PRESETS.items():
        box = bool(p.get("bg"))
        lines.append(f"Style: {name},{font},{float(p['size']) * k:.0f},&H00FFFFFF,&H00FFFFFF,"
                     f"{_ass_color(p.get('bg') or '#000000', 0x33 if box else 0)},&H80000000,{-1 if p['bold'] else 0},0,0,0,100,100,0,0,"
                     f"{3 if box else 1},{round(H / 120) if box else (max(2, round(H / 180)) if p['border'] else 0)},{0 if box else 1},5,0,0,0,1")
    lines += ["", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    spans, _ = FX.title_spans(cut, fxl)
    for a, b, f in spans:
        st = f.get("style", "标题")
        p = FX.TEXT_PRESETS.get(st, FX.TEXT_PRESETS["标题"])
        x = float(p["x"] if f.get("x") is None else f["x"])
        y = float(p["y"] if f.get("y") is None else f["y"])
        px, py = round(W / 2 * (1 + x)), round(H / 2 * (1 - y))
        tags = f"\\pos({px},{py})\\fad(250,250)"
        if f.get("size"):
            tags += f"\\fs{float(f['size']) * k:.0f}"
        if f.get("color"):
            tags += f"\\c{_ass_color(f['color'])[3:]}"
        txt = str(f["text"]).replace("\\", "/").replace("{", "（").replace("}", "）")
        if st == "人名条" and "\n" in txt:     # 名字大、头衔小一号，一眼先看到是谁
            name, _, role = txt.partition("\n")
            fs = (float(f.get("size") or p["size"])) * k
            txt = f"{name}\\N{{\\fs{fs * 0.72:.0f}}}{role.replace(chr(10), ' ')}"
        txt = txt.replace("\n", "\\N")
        lines.append(f"Dialogue: 1,{_ass_time(a)},{_ass_time(b)},{st if st in FX.TEXT_PRESETS else '标题'},,0,0,0,,{{{tags}}}{txt}")
    for a, b, t in caps or []:
        lines.append(f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Sub,,0,0,0,,{t.replace(chr(10), chr(92) + 'N')}")
    dst.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dst, len(spans)


def render(proj: Project, cut: Cut, out: Path, *, full: bool = False, srt: Path | None = None,
           workers: int = 4, ass: Path | None = None, tl: dict | None = None) -> Path:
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
        from . import fx as FX
        beeps = FX.beep_spans(cut, (tl or {}).get("fx") or [])
        if beeps:                            # 哔声：这几处对白静音，同一位置垫 1kHz
            on = "+".join(f"between(t,{x:.3f},{y:.3f})" for x, y in beeps)
            media.run(["-i", str(a), "-filter_complex",
                       f"[0:a]volume=0:enable='{on}'[m];"
                       f"sine=frequency=1000:sample_rate=48000:duration={cut.duration + 1:.3f},volume=0.35,"
                       f"volume=0:enable='not({on})',aformat=channel_layouts=stereo[s];"
                       f"[m][s]amix=inputs=2:duration=first:normalize=0[o]",
                       "-map", "[o]", "-c:a", "pcm_s16le", str(tmp / "audio_beep.wav")])
            a = tmp / "audio_beep.wav"

        # 3) 合成；要烧字幕的话字幕放最后
        out.parent.mkdir(parents=True, exist_ok=True)
        args = ["-i", str(v), "-i", str(a), "-map", "0:v", "-map", "1:a"]
        if ass:
            s = str(ass).replace("\\", "/").replace(":", "\\:")
            args += ["-vf", f"ass='{s}'", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22"]
        elif srt:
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
