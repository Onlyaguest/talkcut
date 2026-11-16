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


def captions(cut: Cut, idx: Index, max_chars: int = 18, fixes: dict | None = None) -> list[tuple[float, float, str]]:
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
    if fixes:   # 字幕改错字（转写认错的人名、术语）：只改字幕，不改转写
        def fx(t: str) -> str:
            for a, b in fixes.items():
                t = t.replace(a, b)
            return t
        merged = [(a, b, fx(t)) for a, b, t in merged]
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


def bgm_audio(proj: Project, src: Path) -> Path:
    """配乐要纯音频：带画面的（mp4）先抽成 wav。"""
    from . import media

    if src.suffix.lower() in (".mp3", ".wav", ".m4a", ".aac", ".flac") and not media.info(src)["has_video"]:
        return src
    dst = proj.proxy_dir / f"配乐_{src.stem}.wav"
    if not dst.exists():
        media.extract_audio(src, dst, rate=48000, channels=2)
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

    from . import fx as FX
    from pyJianYingDraft import KeyframeProperty as KP

    fxl = [f for f in (tl.get("fx") or [])]
    has = lambda k: any(f["kind"] == k for f in fxl)
    specs = [TrackSpec(TrackType.audio, "对话")]
    if has("bgm"):
        specs.append(TrackSpec(TrackType.audio, "配乐"))
    specs.append(TrackSpec(TrackType.video, "画面"))
    if has("filter"):
        specs.append(TrackSpec(TrackType.filter, "滤镜"))
    if has("effect"):
        specs.append(TrackSpec(TrackType.effect, "特效"))
    specs.append(TrackSpec(TrackType.text, "段落标记"))
    if any(f["kind"] == "title" and f.get("style") == "人名条" for f in fxl):
        specs.append(TrackSpec(TrackType.text, "人名条"))
    if any(f["kind"] == "title" and f.get("style") != "人名条" for f in fxl):
        specs.append(TrackSpec(TrackType.text, "标题"))
    script.append_tracks(specs)
    skipped: list[str] = []

    def tr(a: float, b: float) -> Timerange:
        s = int(round(a * US))
        return Timerange(s, int(round(b * US)) - s)

    def inside(a: float, b: float, rs) -> bool:
        m = (a + b) / 2
        return any(x <= m < y for x, y in rs)

    # 画面：每个镜头一段，静音（声音统一走「对话」轨，切机位不会断声）
    mats: dict[str, draft.VideoMaterial] = {}
    by_file: dict[str, draft.VideoMaterial] = {}
    for cam, c in cfg["cameras"].items():   # 同一个文件只导入一次素材（虚拟近景和原机位共用）
        if c["file"] not in by_file:
            by_file[c["file"]] = draft.VideoMaterial(c["file"], material_name=Path(c["file"]).name)
        mats[cam] = by_file[c["file"]]
    grades = [(FX.ranges(cut, f.get("ids")), f) for f in fxl if f["kind"] == "grade"]
    zooms = [(FX.ranges(cut, f.get("ids")), f) for f in fxl if f["kind"] == "zoom"]
    vsegs = []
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
        end_kf = max(0, t.duration - 1)
        for rs, f in grades:                 # 调节：亮度 / 对比度 / 饱和度（剪映「调节」面板里看得到）
            if inside(at.out_s, at.out_e, rs):
                for key, prop in (("brightness", KP.brightness), ("contrast", KP.contrast), ("saturation", KP.saturation)):
                    if f.get(key):
                        v = max(-1.0, min(1.0, float(f[key])))
                        seg.add_keyframe(prop, 0, v)
                        seg.add_keyframe(prop, end_kf, v)
        for rs, f in zooms:                  # 推镜头：在这个范围里从 1 倍慢慢放大到 to 倍
            for x, y in rs:
                if x <= (at.out_s + at.out_e) / 2 < y and y > x:
                    to = float(f.get("to") or 1.15)
                    k0 = 1 + (to - 1) * (at.out_s - x) / (y - x)
                    k1 = 1 + (to - 1) * (at.out_e - x) / (y - x)
                    seg.add_keyframe(KP.scale_x, 0, z * k0)
                    seg.add_keyframe(KP.scale_y, 0, z * k0)
                    seg.add_keyframe(KP.scale_x, end_kf, z * k1)
                    seg.add_keyframe(KP.scale_y, end_kf, z * k1)
        vsegs.append((at, seg))

    # 转场：挂在「前一个」画面片段上
    for f in fxl:
        if f["kind"] != "transition":
            continue
        t0 = FX.sentence_start(cut, f["sid"])
        if t0 is None:
            skipped.append(FX.describe(f) + "（那句已经删了）")
            continue
        pc = next((p for p in cut.pieces if p.out_s - 0.01 <= t0 < p.out_e), None)
        prev = [sg for at, sg in vsegs if pc and abs(at.out_e - pc.out_s) < 1e-4]
        if not prev or prev[0].transition is not None:
            skipped.append(FX.describe(f) + "（那里不是剪点或已有转场）")
            continue
        dur = int(float(f["dur"]) * US) if f.get("dur") else None
        prev[0].add_transition(FX.lookup("转场", f["name"]), duration=dur)

    fade = next((f for f in fxl if f["kind"] == "fade"), None)
    if fade and vsegs:
        if fade.get("in"):
            vsegs[0][1].add_animation(FX.lookup("画面入场", "渐显"), duration=int(float(fade["in"]) * US))
        if fade.get("out"):
            vsegs[-1][1].add_animation(FX.lookup("画面出场", "渐隐"), duration=int(float(fade["out"]) * US))
    for at, sg in vsegs:
        script.add_segment(sg, "画面")

    # 对话：每个音频片段一段，两头 30 毫秒淡入淡出防爆音（片头片尾按「淡入淡出」设置）
    amat = draft.AudioMaterial(str(master_audio_for_draft(proj)))
    for i, pc in enumerate(cut.pieces):
        t = tr(pc.out_s, pc.out_e)
        src0 = max(0, min(int(round(pc.src_s * US)), amat.duration - t.duration))
        seg = draft.AudioSegment(amat, t, source_timerange=Timerange(src0, t.duration))
        fi = fo = min(30_000, t.duration // 4)
        if fade and i == 0 and fade.get("in"):
            fi = min(int(float(fade["in"]) * US), t.duration // 2)
        if fade and i == len(cut.pieces) - 1 and fade.get("out"):
            fo = min(int(float(fade["out"]) * US), t.duration // 2)
        seg.add_fade(fi, fo)
        script.add_segment(seg, "对话")

    # 配乐：铺满范围（短了就循环），压在人声下面，两头淡入淡出
    for f in fxl:
        if f["kind"] != "bgm":
            continue
        if not Path(f["file"]).exists():
            skipped.append(FX.describe(f) + "（配乐文件找不到了）")
            continue
        bpath = bgm_audio(proj, Path(f["file"]))
        bmat = draft.AudioMaterial(str(bpath))
        for a, b in FX.ranges(cut, f.get("ids")):
            t = a
            pieces_b = []
            while t < b - 0.05:
                d = min(b - t, bmat.duration / US)
                seg = draft.AudioSegment(bmat, tr(t, t + d), source_timerange=Timerange(0, tr(t, t + d).duration),
                                         volume=float(f.get("volume", 0.25)))
                pieces_b.append(seg)
                t += d
            fd = int(float(f.get("fade", 2)) * US)
            for k, seg in enumerate(pieces_b):
                seg.add_fade(min(fd, seg.duration // 3) if k == 0 else 20_000,
                             min(fd, seg.duration // 3) if k == len(pieces_b) - 1 else 20_000)
                script.add_segment(seg, "配乐")

    for f in fxl:
        if f["kind"] == "filter":
            for a, b in FX.ranges(cut, f.get("ids")):
                script.add_filter(FX.lookup("滤镜", f["name"]), tr(a, b), "滤镜", intensity=float(f.get("strength", 100)))
        elif f["kind"] == "effect":
            for a, b in FX.ranges(cut, f.get("ids")):
                script.add_effect(FX.lookup("特效", f["name"]), tr(a, b), "特效")

    # 段落标记：透明文字，只在时间线上显示段名，导出看不见
    for sec, (a, b) in zip(tl["sections"], cut.section_ranges):
        if b > a:
            script.add_segment(draft.TextSegment(f"【{sec['name']}】", tr(a, b),
                                                 style=TextStyle(size=4, alpha=0.0)), "段落标记")

    # 标题 / 人名条 / 金句 / 章节：挂在句子上；同一轨不能重叠，后一个顶掉前一个的尾巴
    titles = []
    for f in fxl:
        if f["kind"] != "title":
            continue
        t0 = FX.sentence_start(cut, f["sid"])
        if t0 is None:
            skipped.append(FX.describe(f) + "（那句已经删了）")
            continue
        p = FX.TEXT_PRESETS.get(f.get("style", "标题"), FX.TEXT_PRESETS["标题"])
        a = max(0.0, t0 + float(f.get("offset", 0)))
        titles.append([a, min(cut.duration, a + float(f.get("dur") or p["dur"])), f])
    for track in ("人名条", "标题"):        # 人名条单独一轨，和标题/金句可以同时出现
        tt = sorted([x for x in titles if (x[2].get("style") == "人名条") == (track == "人名条")], key=lambda x: x[0])
        for i in range(len(tt) - 1):
            tt[i][1] = min(tt[i][1], tt[i + 1][0] - 0.01)
        for a, b, f in tt:
            if b - a < 0.3:
                skipped.append(FX.describe(f) + "（和下一个挨得太近）")
                continue
            script.add_segment(FX.text_segment(f["text"], tr(a, b), style=f.get("style", "标题"),
                                               font=f.get("font"), size=f.get("size"), color=f.get("color"),
                                               y=f.get("y"), intro=f.get("intro"), outro=f.get("outro"),
                                               loop=f.get("loop"), huazi=f.get("huazi")), track)

    if st.get("subtitles", True):
        srt = write_srt(proj.out_dir / "字幕.srt", captions(cut, idx, int(st.get("sub_max_chars") or 18), tl.get("text_fix")))
        ss = next((f for f in fxl if f["kind"] == "subtitle_style"), None)
        if ss:
            ref = draft.TextSegment("参考", Timerange(0, US),
                                    font=FX.lookup("字体", ss["font"]) if ss.get("font") else None,
                                    style=TextStyle(size=float(ss.get("size") or 6), align=1, auto_wrapping=True,
                                                    color=FX._hex(ss["color"]) if ss.get("color") else (1.0, 1.0, 1.0)),
                                    border=draft.TextBorder(width=40.0) if ss.get("border") else None)
            if ss.get("huazi"):
                ref.add_effect(str(ss["huazi"]))
            script.import_srt(str(srt), "字幕", style_reference=ref,
                              clip_settings=ClipSettings(transform_y=float(ss.get("y", -0.8))))
        else:
            script.import_srt(str(srt), "字幕", text_style=TextStyle(size=6, align=1, auto_wrapping=True),
                              clip_settings=ClipSettings(transform_y=-0.8))
    if skipped:
        print("  ⚠ 这些包装没放进草稿：" + "；".join(skipped))
    script.save()
    path = folder / name
    # Mac 版剪映读 draft_info.json，Windows 版读 draft_content.json：两个都写一份，内容相同
    import shutil
    shutil.copyfile(path / "draft_content.json", path / "draft_info.json")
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
