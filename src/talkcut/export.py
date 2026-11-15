"""出成品：字幕 SRT、剪映草稿（只用 pyJianYingDraft）、PR/达芬奇 XML（OpenTimelineIO）、剪辑单。"""
from __future__ import annotations

import os
import platform
import re
from pathlib import Path

from .project import Project
from .timeline import Cut, Index, settings_of
from .transcribe import fmt_t

US = 1_000_000
_SUB_STRIP = "，。、；：,.;:！？!?…"


# ---------------- 字幕 ----------------

def _srt_ts(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def captions(cut: Cut, idx: Index, max_chars: int = 18) -> list[tuple[float, float, str]]:
    """成片时间轴上的字幕条：按标点和字数断行，去掉句末标点（中文字幕习惯）。"""
    out: list[tuple[float, float, str]] = []
    for pc in cut.pieces:
        for sp in pc.spans:
            s = idx.by_id[sp.sid]
            base = idx.base[sp.sid]
            toks = s["tokens"][sp.g0 - base: sp.g1 - base + 1]
            buf: list = []

            def flush():
                if not buf:
                    return
                text = "".join(t[0] for t in buf)
                text = re.sub(f"[{re.escape(_SUB_STRIP)}]+", " ", text).strip()
                if text:
                    a = sp.out_s + (buf[0][1] - sp.s)
                    b = sp.out_s + (buf[-1][2] - sp.s)
                    out.append((max(a, pc.out_s), min(b + 0.15, pc.out_e), text))
                buf.clear()

            for t in toks:
                buf.append(t)
                n = sum(len(x[0]) for x in buf)
                if (t[0][-1:] in _SUB_STRIP and n >= max_chars * 0.5) or n >= max_chars:
                    flush()
            flush()
    # 不重叠：前一条压到下一条开始前；压完太短（<0.3 秒）就并进下一条
    merged: list[tuple[float, float, str]] = []
    for a, b, t in out:
        if merged:
            pa, pb, pt = merged[-1]
            if pb > a - 0.01:
                if a - 0.01 - pa < 0.3:
                    merged[-1] = (pa, max(b, pb), f"{pt} {t}")
                    continue
                merged[-1] = (pa, a - 0.01, pt)
        merged.append((a, b, t))
    return merged


def write_srt(path: Path, caps: list[tuple[float, float, str]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for i, (a, b, t) in enumerate(caps, 1):
        lines += [str(i), f"{_srt_ts(a)} --> {_srt_ts(b)}", t, ""]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# ---------------- 剪映草稿 ----------------

def default_draft_dir() -> Path | None:
    """剪映专业版默认草稿位置（剪映里「全局设置 → 草稿位置」可以看到）。"""
    home = Path.home()
    cands: list[Path] = []
    if platform.system() == "Darwin":
        cands.append(home / "Movies/JianyingPro/User Data/Projects/com.lveditor.draft")
    elif platform.system() == "Windows":
        la = os.environ.get("LOCALAPPDATA")
        if la:
            cands.append(Path(la) / "JianyingPro/User Data/Projects/com.lveditor.draft")
    for c in cands:
        if c.is_dir():
            return c
    return None


def master_audio_for_draft(proj: Project) -> Path:
    """剪映的音频轨只收纯音频文件：把主音轨抽成 48k WAV（只抽一次）。"""
    from . import media

    cfg = proj.config()
    src = Path(cfg["master_audio"])
    info = media.info(src)
    if not info["has_video"] and src.suffix.lower() in (".wav", ".mp3", ".m4a", ".aac", ".flac"):
        return src
    dst = proj.proxy_dir / "主音轨.wav"
    if not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime:
        print("· 抽主音轨给剪映用（只抽一次）…")
        media.extract_audio(src, dst, rate=48000, channels=min(2, max(1, info["audio_channels"])))
    return dst


def write_draft(proj: Project, cut: Cut, idx: Index, tl: dict, version: int) -> Path:
    import pyJianYingDraft as draft
    from pyJianYingDraft import ClipSettings, TextStyle, Timerange, TrackSpec, TrackType

    cfg = proj.config()
    st = settings_of(tl)
    canvas = cfg["canvas"]
    folder = Path(cfg.get("draft_dir") or "") if cfg.get("draft_dir") else (default_draft_dir() or proj.root / "剪映草稿")
    folder.mkdir(parents=True, exist_ok=True)
    name = cfg.get("draft_name") or f"{cfg['name']}·AI剪辑"
    df = draft.DraftFolder(str(folder))
    script = df.create_draft(name, int(canvas["width"]), int(canvas["height"]), int(round(cut.fps)), allow_replace=True)

    script.append_tracks([
        TrackSpec(TrackType.audio, "对话"),
        TrackSpec(TrackType.video, "画面"),
        TrackSpec(TrackType.text, "段落标记"),
    ])

    def tr(a: float, b: float) -> Timerange:
        s = int(round(a * US))
        return Timerange(s, int(round(b * US)) - s)

    # 画面：每个镜头一段，静音（声音统一走「对话」轨，切机位不会断声）
    mats: dict[str, draft.VideoMaterial] = {}
    by_file: dict[str, draft.VideoMaterial] = {}
    for cam, c in cfg["cameras"].items():   # 同一个文件只导入一次素材（虚拟近景和原机位共用）
        if c["file"] not in by_file:
            by_file[c["file"]] = draft.VideoMaterial(c["file"], material_name=Path(c["file"]).name)
        mats[cam] = by_file[c["file"]]
    for at in cut.atoms:
        c = cfg["cameras"][at.camera]
        t = tr(at.out_s, at.out_e)
        src0 = int(round((at.src_s + float(c.get("offset", 0))) * US))
        mat = mats[at.camera]
        src0 = max(0, min(src0, mat.duration - t.duration))
        z = float(c.get("zoom") or 1.0)
        clip = None
        if z > 1.0:   # 虚拟近景：放大并把 (cx, cy) 移到画面中心
            clip = ClipSettings(scale_x=z, scale_y=z, transform_x=-(float(c["cx"]) - 0.5) * 2 * z,
                                transform_y=(float(c["cy"]) - 0.5) * 2 * z)
        seg = draft.VideoSegment(mat, t, source_timerange=Timerange(src0, t.duration), volume=0.0, clip_settings=clip)
        script.add_segment(seg, "画面")

    # 对话：每个音频片段一段，两头 30 毫秒淡入淡出防爆音
    amat = draft.AudioMaterial(str(master_audio_for_draft(proj)))
    for pc in cut.pieces:
        t = tr(pc.out_s, pc.out_e)
        src0 = max(0, min(int(round(pc.src_s * US)), amat.duration - t.duration))
        seg = draft.AudioSegment(amat, t, source_timerange=Timerange(src0, t.duration))
        fade = min(30_000, t.duration // 4)
        seg.add_fade(fade, fade)
        script.add_segment(seg, "对话")

    # 段落标记：透明文字，只在时间线上显示段名，导出看不见
    for sec, (a, b) in zip(tl["sections"], cut.section_ranges):
        if b > a:
            script.add_segment(draft.TextSegment(f"【{sec['name']}】", tr(a, b),
                                                 style=TextStyle(size=4, alpha=0.0)), "段落标记")

    if st.get("subtitles", True):
        srt = write_srt(proj.out_dir / "字幕.srt", captions(cut, idx, int(st.get("sub_max_chars") or 18)))
        script.import_srt(str(srt), "字幕", text_style=TextStyle(size=6, align=1, auto_wrapping=True),
                          clip_settings=ClipSettings(transform_y=-0.8))
    script.save()
    path = folder / name
    (proj.out_dir).mkdir(parents=True, exist_ok=True)
    (proj.out_dir / "剪映草稿位置.txt").write_text(f"{path}\n第 {version} 版\n", encoding="utf-8")
    return path


# ---------------- PR / 达芬奇 XML ----------------

def write_xml(proj: Project, cut: Cut, out: Path) -> Path:
    import opentimelineio as otio

    cfg = proj.config()
    fps = cut.fps
    tl = otio.schema.Timeline(name=cfg["name"])
    vtrack = otio.schema.Track(name="画面", kind=otio.schema.TrackKind.Video)
    atrack = otio.schema.Track(name="对话", kind=otio.schema.TrackKind.Audio)

    def rt(sec: float) -> otio.opentime.RationalTime:
        return otio.opentime.RationalTime(round(sec * fps), fps)

    def ref(path: str, dur: float):
        return otio.schema.ExternalReference(
            target_url=Path(path).resolve().as_uri(),
            available_range=otio.opentime.TimeRange(rt(0), rt(dur)))

    from . import media
    durs = {cam: media.info(c["file"])["duration"] for cam, c in cfg["cameras"].items()}
    for at in cut.atoms:
        c = cfg["cameras"][at.camera]
        n = round((at.out_e - at.out_s) * fps)
        clip = otio.schema.Clip(name=f"{at.camera}", media_reference=ref(c["file"], durs[at.camera]),
                                source_range=otio.opentime.TimeRange(rt(at.src_s + float(c.get("offset", 0))),
                                                                     otio.opentime.RationalTime(n, fps)))
        vtrack.append(clip)
    master = cfg["master_audio"]
    mdur = media.info(master)["duration"]
    for pc in cut.pieces:
        n = round((pc.out_e - pc.out_s) * fps)
        atrack.append(otio.schema.Clip(name="对话", media_reference=ref(master, mdur),
                                       source_range=otio.opentime.TimeRange(rt(pc.src_s), otio.opentime.RationalTime(n, fps))))
    tl.tracks.append(vtrack)
    tl.tracks.append(atrack)
    out.parent.mkdir(parents=True, exist_ok=True)
    otio.adapters.write_to_file(tl, str(out), adapter_name="fcp_xml")
    return out


# ---------------- 剪辑单（人读） ----------------

def write_cut_sheet(proj: Project, cut: Cut, idx: Index, tl: dict, version: int) -> Path:
    cfg = proj.config()
    names = {k: v.get("name") or k for k, v in cfg.get("speakers", {}).items()}
    lines = [f"# 成片稿 · 第 {version} 版 · 时长 {fmt_t(cut.duration)}", "",
             "时间是成片时间（和剪映播放头一致）；[S0123] 是句子编号，括号里是原素材时间；→A 表示这里用 A 机位。", ""]
    shot_at = [(sh.out_s, sh.camera) for sh in cut.shots]
    si = 0
    sec_of = {}
    for i, sec in enumerate(tl["sections"]):
        for sid in sec["items"]:
            sec_of[sid] = i
    cur_sec = -1
    cur_spk = None
    para: list[str] = []

    def flush():
        if para:
            lines.append(" ".join(para))
            lines.append("")
            para.clear()

    for pc in cut.pieces:
        for sp in pc.spans:
            sec = sp.sec
            if sec != cur_sec:
                flush()
                a, b = cut.section_ranges[sec]
                lines.append(f"## 段{sec + 1}「{tl['sections'][sec]['name']}」 {fmt_t(a)}–{fmt_t(b)}（{b - a:.0f} 秒）")
                lines.append("")
                cur_sec, cur_spk = sec, None
            if sp.spk != cur_spk:
                flush()
                para.append(f"**{names.get(sp.spk, sp.spk)}** `{fmt_t(sp.out_s)}`")
                cur_spk = sp.spk
            cam = ""
            while si < len(shot_at) and shot_at[si][0] <= sp.out_s + 1e-6:
                cam = f"→{shot_at[si][1]} "
                si += 1
            s = idx.by_id[sp.sid]
            base = idx.base[sp.sid]
            text = "".join(t[0] for t in s["tokens"][sp.g0 - base: sp.g1 - base + 1])
            partial = "" if (sp.g0 - base == 0 and sp.g1 - base == len(s["tokens"]) - 1) else "✂"
            para.append(f"{cam}[{sp.sid}{partial}]{text}")
    flush()
    p = proj.out_dir / "成片稿.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines), encoding="utf-8")
    return p
