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
    if has("beep"):
        specs.append(TrackSpec(TrackType.audio, "哔声"))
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
    beeps = FX.beep_spans(cut, fxl)
    for i, pc in enumerate(cut.pieces):
        t = tr(pc.out_s, pc.out_e)
        src0 = max(0, min(int(round(pc.src_s * US)), amat.duration - t.duration))
        seg = draft.AudioSegment(amat, t, source_timerange=Timerange(src0, t.duration))
        for a, b in beeps:                   # 哔声处：这几个字的对白音量拉到 0（剪映「音量」关键帧里看得到）
            lo, hi = max(a, pc.out_s), min(b, pc.out_e)
            if hi <= lo:
                continue
            o0, o1 = int((lo - pc.out_s) * US), int((hi - pc.out_s) * US)
            if o0 > 10_000:
                seg.add_keyframe(o0 - 10_000, 1.0)
            seg.add_keyframe(o0, 0.0)
            seg.add_keyframe(o1, 0.0)
            if o1 + 10_000 < t.duration:
                seg.add_keyframe(o1 + 10_000, 1.0)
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

    if beeps:
        bmat2 = draft.AudioMaterial(str(FX.beep_wav(proj)))
        for a, b in beeps:
            bt = tr(a, min(b, a + bmat2.duration / US))
            script.add_segment(draft.AudioSegment(bmat2, bt, source_timerange=Timerange(0, bt.duration)), "哔声")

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
        # 没设字幕样式也用「看得清」的默认：粗体、描边、清楚的字体（11-24）
        ss = ss or {}
        ref = draft.TextSegment("参考", Timerange(0, US),
                                font=FX.lookup("字体", ss.get("font") or FX.CLEAR_FONT),
                                style=TextStyle(size=float(ss.get("size") or FX.SUB_SIZE), bold=True, align=1, auto_wrapping=True,
                                                color=FX._hex(ss["color"]) if ss.get("color") else (1.0, 1.0, 1.0)),
                                border=draft.TextBorder(width=FX.BORDER_W) if ss.get("border", True) else None)
        if ss.get("huazi"):
            ref.add_effect(str(ss["huazi"]))
        script.import_srt(str(srt), "字幕", style_reference=ref,
                          clip_settings=ClipSettings(transform_y=float(ss.get("y", -0.8))))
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

def timeline_markers(cut: Cut, tl: dict | None) -> list[tuple[str, float, float, str]]:
    """导出到达芬奇 / PR / Final Cut 的时间线标记：(名字, 成片秒, 时长, 颜色)。
    段落（蓝）、标题 / 人名条 / 金句 / 章节（黄，名字就是要上屏的字）、人在软件里加过的标记（读回后原样带回去）。
    talkcut import 也用它算「导出时有哪些标记」，跟人改过的比。"""
    import opentimelineio as otio

    from . import fx as FX

    out: list[tuple[str, float, float, str]] = []
    if not tl:
        return out
    for sec, (a, b) in zip(tl["sections"], cut.section_ranges):
        if b > a:
            out.append((f"【段落】{sec['name']}", a, b - a, otio.schema.MarkerColor.BLUE))
    for f in tl.get("fx") or []:
        if f["kind"] == "title":
            t0 = FX.sentence_start(cut, f["sid"])
            if t0 is not None:
                p = FX.TEXT_PRESETS.get(f.get("style", "标题"), FX.TEXT_PRESETS["标题"])
                out.append((f"【{f.get('style', '标题')}】{f['text'].replace(chr(10), ' / ')}", t0 + float(f.get("offset", 0)),
                            float(f.get("dur") or p["dur"]), otio.schema.MarkerColor.YELLOW))
    for m in tl.get("marks") or []:
        t0 = FX.sentence_start(cut, m["sid"])
        if t0 is not None:
            out.append((m["name"], max(0.0, t0 + float(m.get("offset", 0))), float(m.get("dur") or 0),
                        m.get("color") or otio.schema.MarkerColor.RED))
    return out


def sequence_name(cfg: dict, version: int | None) -> str:
    """序列 / 工程名里带上第几版：人改完导出时，talkcut import 靠它认出是从哪一版改的。"""
    return f"{cfg['name']} · 第{version}版" if version else cfg["name"]


def write_xml(proj: Project, cut: Cut, out: Path, tl: dict | None = None, idx: Index | None = None,
              version: int | None = None) -> Path:
    """达芬奇 / PR / FCP7 都能导入的 XML（FCP7 xmeml）。

    带过去的：按机位切好的画面、对白、配乐（按音量）、章节之间的叠化转场、
    段落 / 标题 / 人名条 / 金句做成时间线标记（名字就是文字）。字幕另出一份 SRT，两边都能导入。
    带不过去的：剪映的滤镜和特效名、虚拟近景的放大、文字样式和花字（各软件格式不通），见交付包里的说明。
    """
    import opentimelineio as otio

    from . import fx as FX
    from . import media

    cfg = proj.config()
    fps = cut.fps
    fxl = (tl or {}).get("fx") or []
    otl = otio.schema.Timeline(name=sequence_name(cfg, version))
    if version:
        otl.metadata["talkcut"] = {"version": version, "project": cfg["name"]}
    vtrack = otio.schema.Track(name="画面", kind=otio.schema.TrackKind.Video)
    atrack = otio.schema.Track(name="对话", kind=otio.schema.TrackKind.Audio)

    def rt(sec: float) -> otio.opentime.RationalTime:
        return otio.opentime.RationalTime(round(sec * fps), fps)

    def ref(path: str, dur: float):
        return otio.schema.ExternalReference(
            target_url=Path(path).resolve().as_uri(),
            available_range=otio.opentime.TimeRange(rt(0), rt(dur)))

    durs = {cam: media.info(c["file"])["duration"] for cam, c in cfg["cameras"].items()}

    # 转场：章节开头那句前面的剪点（和剪映草稿同一套规则）
    trans_at: dict[int, tuple[str, float]] = {}
    for f in fxl:
        if f["kind"] == "transition":
            t0 = FX.sentence_start(cut, f["sid"])
            pc = next((p for p in cut.pieces if t0 is not None and p.out_s - 0.01 <= t0 < p.out_e), None)
            if pc is not None:
                trans_at[round(pc.out_s * fps)] = (f["name"], float(f.get("dur") or 0.5))

    for at in cut.atoms:
        c = cfg["cameras"][at.camera]
        n = round((at.out_e - at.out_s) * fps)
        start_f = round(at.out_s * fps)
        if start_f in trans_at and len(vtrack) and isinstance(vtrack[-1], otio.schema.Clip):
            name, d = trans_at.pop(start_f)
            half = max(1, round(d * fps / 2))
            vtrack.append(otio.schema.Transition(
                name=f"叠化（剪映里是「{name}」）", transition_type=otio.schema.TransitionTypes.SMPTE_Dissolve,
                in_offset=otio.opentime.RationalTime(half, fps), out_offset=otio.opentime.RationalTime(half, fps)))
        label = at.camera + ("（放大）" if c.get("zoom") else "")
        clip = otio.schema.Clip(name=label, media_reference=ref(c["file"], durs[at.camera]),
                                source_range=otio.opentime.TimeRange(rt(at.src_s + float(c.get("offset", 0))),
                                                                     otio.opentime.RationalTime(n, fps)))
        vtrack.append(clip)
    master = cfg["master_audio"]
    mdur = media.info(master)["duration"]
    beeps = FX.beep_spans(cut, fxl)
    for pc in cut.pieces:
        n = round((pc.out_e - pc.out_s) * fps)
        holes = [(max(a, pc.out_s), min(b, pc.out_e)) for a, b in beeps if min(b, pc.out_e) > max(a, pc.out_s)]
        if not holes:
            atrack.append(otio.schema.Clip(name="对话", media_reference=ref(master, mdur),
                                           source_range=otio.opentime.TimeRange(rt(pc.src_s), otio.opentime.RationalTime(n, fps))))
            continue
        # 哔声处把对白切开、中间留空（帧对齐，总长和原片段一致）
        f0, fend = round(pc.out_s * fps), round(pc.out_s * fps) + n
        cur = f0
        for a, b in holes:
            ha, hb = max(cur, round(a * fps)), min(fend, max(round(b * fps), round(a * fps) + 1))
            if ha > cur:
                atrack.append(otio.schema.Clip(name="对话", media_reference=ref(master, mdur), source_range=otio.opentime.TimeRange(
                    otio.opentime.RationalTime(round(pc.src_s * fps) + (cur - f0), fps), otio.opentime.RationalTime(ha - cur, fps))))
            if hb > ha:
                atrack.append(otio.schema.Gap(source_range=otio.opentime.TimeRange(rt(0), otio.opentime.RationalTime(hb - ha, fps))))
            cur = max(cur, hb)
        if fend > cur:
            atrack.append(otio.schema.Clip(name="对话", media_reference=ref(master, mdur), source_range=otio.opentime.TimeRange(
                otio.opentime.RationalTime(round(pc.src_s * fps) + (cur - f0), fps), otio.opentime.RationalTime(fend - cur, fps))))
    otl.tracks.append(vtrack)
    otl.tracks.append(atrack)
    if beeps:
        bw = FX.beep_wav(proj)
        btr = otio.schema.Track(name="哔声", kind=otio.schema.TrackKind.Audio)
        cur = 0
        for a, b in beeps:
            ha, hb = max(cur, round(a * fps)), max(round(b * fps), round(a * fps) + 1)
            if ha > cur:
                btr.append(otio.schema.Gap(source_range=otio.opentime.TimeRange(rt(0), otio.opentime.RationalTime(ha - cur, fps))))
            btr.append(otio.schema.Clip(name="哔", media_reference=ref(str(bw), 3.0),
                                        source_range=otio.opentime.TimeRange(rt(0), otio.opentime.RationalTime(min(hb - ha, int(3 * fps)), fps))))
            cur = ha + min(hb - ha, int(3 * fps))
        otl.tracks.append(btr)

    # 配乐：单独一条音轨，循环铺满范围
    for f in fxl:
        if f["kind"] != "bgm" or not Path(f["file"]).exists():
            continue
        bpath = bgm_audio(proj, Path(f["file"]))
        bd = media.info(bpath)["duration"]
        btrack = otio.schema.Track(name=f"配乐（音量 {f.get('volume', 0.25)}，进软件后自己拉低）", kind=otio.schema.TrackKind.Audio)
        cursor = 0.0
        for a, b in FX.ranges(cut, f.get("ids")):
            if a - cursor > 1 / fps:
                btrack.append(otio.schema.Gap(source_range=otio.opentime.TimeRange(rt(0), rt(a - cursor))))
            t = a
            while t < b - 0.05:
                d = min(b - t, bd)
                k = sum(1 for x in btrack if isinstance(x, otio.schema.Clip)) + 1
                btrack.append(otio.schema.Clip(name=f"配乐 {k}", media_reference=ref(str(bpath), bd),
                                               source_range=otio.opentime.TimeRange(rt(0), rt(d))))
                t += d
            cursor = b
        otl.tracks.append(btrack)

    # 标记：段落、标题、人名条、金句、人加的标记（达芬奇 / PR 里都显示成时间线上的标记，文字在标记名里）
    for name, t, d, color in timeline_markers(cut, tl):
        otl.tracks.markers.append(otio.schema.Marker(
            name=name, color=color, marked_range=otio.opentime.TimeRange(rt(t), rt(max(1 / fps, d)))))

    out.parent.mkdir(parents=True, exist_ok=True)
    otio.adapters.write_to_file(otl, str(out), adapter_name="fcp_xml")
    # 达芬奇 18.5 起还能直接导入 OTIO（文件 → 导入 → 时间线），同一份时间线再存一份
    otio.adapters.write_to_file(otl, str(out.with_suffix(".otio")), adapter_name="otio_json")
    return out


def _fcp_rate(fps: float):
    from fractions import Fraction

    if abs(fps - round(fps)) > 0.001:          # 29.97 / 23.976 / 59.94
        return Fraction(round(fps) * 1000, 1001)
    return Fraction(round(fps))


def write_fcpxml(proj: Project, cut: Cut, out: Path, tl: dict | None = None, version: int | None = None) -> Path:
    """Final Cut Pro（10.6.8 以上）用的 FCPXML 1.11；达芬奇也能导入。

    结构照 auto-editor 的 fcp11 导出（Unlicense，https://github.com/WyattBlue/auto-editor src/exports/fcp11.nim）：
    resources 里每个素材一个 format + asset，spine 里按成片顺序排 asset-clip，标记挂在它开始时所在的片段上（片段自己的时间）。
    单机位（机位文件就是主音轨）：spine 就是一段段画面+声音；多机位或外录音：spine 放画面（静音），
    主音轨片段作为下挂片段（lane -1）跟着走——talkcut import 读回时认的就是主音轨那些片段。
    带不过去：转场、哔声、配乐、滤镜特效和文字样式（Final Cut 里另做）。
    """
    import xml.etree.ElementTree as ET

    from . import media

    cfg = proj.config()
    rate = _fcp_rate(cut.fps)

    def ft(frames: int) -> str:                   # 帧数 → FCPXML 时间
        return "0s" if frames == 0 else f"{frames * rate.denominator}/{rate.numerator}s"

    def fr(sec: float) -> int:
        return round(sec * cut.fps)

    master = str(Path(cfg["master_audio"]).resolve())
    cams = {k: str(Path(v["file"]).resolve()) for k, v in cfg["cameras"].items()}
    single = all(f == master for f in cams.values())
    files = list(dict.fromkeys([*cams.values(), master]))

    root = ET.Element("fcpxml", version="1.11")
    res = ET.SubElement(root, "resources")
    cv = cfg.get("canvas", {})
    ET.SubElement(res, "format", id="r1", name="FFVideoFormatRateUndefined", frameDuration=ft(1),
                  width=str(cv.get("width") or 1920), height=str(cv.get("height") or 1080),
                  colorSpace="1-1-1 (Rec. 709)")
    aid: dict[str, str] = {}
    for i, f in enumerate(files):
        mi = media.info(f)
        aid[f] = f"r{i + 2}"
        has_v = "1" if f in cams.values() else "0"
        a = ET.SubElement(res, "asset", id=aid[f], name=Path(f).stem, start="0s", hasVideo=has_v, format="r1",
                          hasAudio="1", audioSources="1", audioChannels="2", duration=ft(fr(mi["duration"])))
        ET.SubElement(a, "media-rep", kind="original-media", src=Path(f).as_uri())

    lib = ET.SubElement(root, "library")
    ev = ET.SubElement(lib, "event", name="talkcut")
    pj = ET.SubElement(ev, "project", name=sequence_name(cfg, version))
    seq = ET.SubElement(pj, "sequence", format="r1", tcStart="0s", tcFormat="NDF", audioLayout="stereo", audioRate="48k")
    spine = ET.SubElement(seq, "spine")

    placed: list[tuple[int, int, int, ET.Element]] = []      # (成片起帧, 成片止帧, 片段内起点帧, 元素)
    for at in cut.atoms:
        f = cams[at.camera]
        off = float(cfg["cameras"][at.camera].get("offset", 0))
        o, n, st = fr(at.out_s), fr(at.out_e) - fr(at.out_s), fr(at.src_s + off)
        if n <= 0:
            continue
        label = at.camera + ("（放大）" if cfg["cameras"][at.camera].get("zoom") else "")
        el = ET.SubElement(spine, "asset-clip", name=label, ref=aid[f], offset=ft(o), duration=ft(n), start=ft(st),
                           tcFormat="NDF")
        if not single:
            ET.SubElement(el, "adjust-volume", amount="-96dB")
        placed.append((o, o + n, st, el))
    if not single:
        # 主音轨片段挂在它开始时所在的画面片段下面（lane -1），时间用画面片段自己的
        for pc in cut.pieces:
            o, n = fr(pc.out_s), fr(pc.out_e) - fr(pc.out_s)
            host = next((p for p in placed if p[0] <= o < p[1]), None)
            if host is None or n <= 0:
                continue
            ET.SubElement(host[3], "asset-clip", name="对话", ref=aid[master], lane="-1",
                          offset=ft(host[2] + o - host[0]), duration=ft(n), start=ft(fr(pc.src_s)), tcFormat="NDF")
    for name, t, d, _color in timeline_markers(cut, tl):
        o = fr(t)
        host = next((p for p in placed if p[0] <= o < p[1]), None)
        if host is None:
            continue
        ET.SubElement(host[3], "marker", start=ft(host[2] + o - host[0]), duration=ft(max(1, min(fr(d), host[1] - o))),
                      value=name)
    # FCPXML 里元素的先后有要求：标记要排在下挂片段前面
    for _, _, _, el in placed:
        kids = list(el)
        order = {"adjust-volume": 0, "marker": 1, "asset-clip": 2}
        kids.sort(key=lambda k: order.get(k.tag, 3))
        for k in list(el):
            el.remove(k)
        el.extend(kids)

    ET.indent(root, space="  ")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n\n' + ET.tostring(root, encoding="unicode") + "\n",
                   encoding="utf-8")
    return out


def write_nle_package(proj: Project, cut: Cut, idx: Index, tl: dict, version: int) -> Path:
    """给达芬奇 / PR 的交付包：时间线 XML + 字幕 SRT + 一页说明。"""
    from . import fx as FX

    st = settings_of(tl)
    d = proj.out_dir / f"达芬奇PR交付包_第{version}版"
    d.mkdir(parents=True, exist_ok=True)
    write_xml(proj, cut, d / "时间线.xml", tl, idx, version)
    write_fcpxml(proj, cut, d / "时间线.fcpxml", tl, version)
    write_srt(d / "字幕.srt", captions(cut, idx, int(st.get("sub_max_chars") or 18), tl.get("text_fix")))
    fxl = tl.get("fx") or []
    lost = [FX.describe(f) for f in fxl if f["kind"] in ("filter", "effect", "grade", "zoom", "fade", "subtitle_style")]
    lost += [FX.describe(f) + "（只带过去文字和时间，样式要在软件里做）" for f in fxl if f["kind"] == "title"]
    cams = [c for c, v in proj.config()["cameras"].items() if v.get("zoom")]
    lines = [
        f"# 达芬奇 / PR 交付包 · 第 {version} 版 · 成片 {fmt_t(cut.duration)}", "",
        "## 怎么打开", "",
        "- **达芬奇**：文件 → 导入 → 时间线 → 选「时间线.xml」（勾上「自动导入源片段到媒体池」；达芬奇 18.5 以上也可以选「时间线.otio」）。字幕：在媒体池里导入「字幕.srt」，拖到时间线上方。",
        "- **PR**：文件 → 导入 → 选「时间线.xml」，会生成一个序列。字幕：文件 → 导入「字幕.srt」，拖到时间线上，生成字幕轨。",
        "- **Final Cut Pro**：文件 → 导入 → XML → 选「时间线.fcpxml」（转场、哔声、配乐这版不带，见下面）。",
        "- 素材要在原来的位置（xml 里记的是素材的绝对路径）；换了电脑或盘符，软件会提示离线，「重新链接」到素材文件夹就行。", "",
        "## 改完了，让剪辑台读回来", "",
        "在软件里改完（删段、挪顺序、拖出入点、加标记都行），导出一份时间线，放进素材文件夹，跟 AI 说「我在达芬奇里改完了，读回来」：",
        "- **达芬奇**：文件 → 导出 → 时间线 → 选「FCP 7 XML」（.xml），也可以选 FCPXML、EDL 或 OTIO",
        "- **PR**：文件 → 导出 → Final Cut Pro XML",
        "- **Final Cut Pro**：文件 → 导出 XML（.fcpxml）",
        f"- 序列名里的「第{version}版」别删（删了也行，AI 读回时会问是从第几版改的）。",
        "- AI 会说清你改了哪几处，存成新的一版，之后 AI 再改时不会盖掉你改过的地方。", "",
        "## 带过去了的", "",
        f"- 按机位切好的画面（{len(cut.atoms)} 段）、对白（{len(cut.pieces)} 段，每个剪点就是剪映里的那个剪点）",
        f"- 章节之间的转场（xml 里统一写成叠化 / Cross Dissolve）：{sum(1 for f in fxl if f['kind'] == 'transition')} 处",
        f"- 配乐：单独一条音轨" if any(f["kind"] == "bgm" for f in fxl) else "- 配乐：没加",
        (f"- 哔声：{len(FX.beep_spans(cut, fxl))} 处，对白在那几个字处已切空，哔声单独一条音轨（素材 剪辑工程/代理/哔声_1kHz.wav，和素材一起拷）"
         if any(f["kind"] == "beep" for f in fxl) else "- 哔声：没加"),
        "- 段落、标题、人名条、金句：做成时间线标记（蓝色 = 段落，黄色 = 字），标记名就是要上屏的文字",
        "- 字幕：字幕.srt（已经按剪辑后的时间排好，错字已改）", "",
        "## 带不过去、要在软件里补的", "",
    ]
    lines += [f"- {x}" for x in lost] or ["- 无"]
    if cams:
        lines.append(f"- 机位 {'、'.join(cams)} 是同一画面放大出来的「虚拟近景」，xml 里是原画面（片段名带「放大」），在软件里给这些片段设缩放")
    lines += ["- 配乐的音量和淡入淡出（xml 里是原音量）", "",
              "原因：滤镜、特效、花字、文字样式在剪映、达芬奇、PR 里各是各的格式，通用时间线（FCP7 XML）里没有对应的写法；"
              "调色、字幕样式建议在达芬奇 / PR 里做成预设，以后每期套用。"]
    (d / "说明.md").write_text("\n".join(lines), encoding="utf-8")
    return d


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
