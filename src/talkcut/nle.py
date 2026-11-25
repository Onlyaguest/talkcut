"""读回人在达芬奇 / PR / Final Cut 里改过的时间线（talkcut import）。

人在软件里改的是「片段」：哪一截原素材、放在成片哪里。剪辑台管的是「句子」。读回分四步：
1. 读文件：FCP7 XML（PR、达芬奇）、OTIO、EDL 走 OpenTimelineIO；FCPXML（Final Cut、达芬奇）自己读，
   读法照 auto-editor 的 fcp11 导入（Unlicense）。只读对白那条轨（用的是主音轨文件的那些片段）和时间线标记。
2. 落到逐字时间戳上：每个片段覆盖了原素材哪几个字 → 还原成剪辑台的时间线（段落 + 句子 + 句内删字），
   字没变、只拖了留白的剪点记进 trims，人加的标记记进 marks。
3. 跟导出的那一版比，分成「删段 / 改出入点 / 加回 / 挪顺序 / 留白 / 标记」说人话。
4. 每一处人改记一条锁（locks）。之后 AI 的修改要是会盖掉它，整次修改不生效（ops.apply_ops 里查）。
"""
from __future__ import annotations

import bisect
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from .timeline import Cut, Index, build, clone, locate
from .transcribe import fmt_t


@dataclass
class NClip:
    rec_s: float
    rec_e: float
    src_s: float
    src_e: float
    media: str = ""


@dataclass
class NMark:
    t: float
    dur: float
    name: str
    color: str = ""


@dataclass
class NTimeline:
    name: str
    fps: float
    fmt: str
    clips: list[NClip]
    marks: list[NMark]
    notes: list[str] = field(default_factory=list)


# ======================= 1. 读文件 =======================

FORMATS = {".xml": "FCP7 XML", ".fcpxml": "FCPXML", ".fcpxmld": "FCPXML", ".otio": "OTIO", ".edl": "EDL"}


def _media_name(url_or_name: str) -> str:
    s = url_or_name or ""
    if "://" in s:
        s = urllib.parse.unquote(urllib.parse.urlparse(s).path)
    s = s.replace("\\", "/").rstrip("/")
    return s.rsplit("/", 1)[-1]


def _pick_dialogue(groups: dict[str, list[NClip]], master_names: set[str], notes: list[str]) -> list[NClip]:
    """几条轨里挑对白轨：片段用的是主音轨文件、且这样的片段最多的那条；名字叫「对话」的优先。"""
    def score(item):
        key, clips = item
        hit = sum(1 for c in clips if c.media in master_names)
        return (hit > 0, "对话" in key, hit)
    if not groups:
        return []
    key, clips = max(groups.items(), key=score)
    hit = [c for c in clips if c.media in master_names]
    if hit:
        if len(hit) < len(clips):
            notes.append(f"对白轨上有 {len(clips) - len(hit)} 个片段不是主音轨素材（空镜、音乐之类），只读主音轨那些")
        return hit
    medias = {c.media for cs in groups.values() for c in cs}
    if len(medias) == 1:
        notes.append(f"文件里的素材名「{next(iter(medias))}」和工程主音轨对不上，只有这一个素材，按它读")
        return clips
    raise ValueError(f"文件里没有用主音轨（{'、'.join(sorted(master_names))}）的片段，读不出对白。"
                     f"文件里的素材：{'、'.join(sorted(medias))[:200]}")


def _read_otio(path: Path, fmt: str, master_names: set[str], fps_hint: float) -> NTimeline:
    import opentimelineio as otio

    if fmt == "EDL":
        obj = otio.adapters.read_from_file(str(path), adapter_name="cmx_3600", rate=fps_hint)
    elif fmt == "FCP7 XML":
        obj = otio.adapters.read_from_file(str(path), adapter_name="fcp_xml")
    else:
        obj = otio.adapters.read_from_file(str(path), adapter_name="otio_json")
    notes: list[str] = []
    if isinstance(obj, otio.schema.Timeline):
        tl = obj
    else:
        tls = [t for t in obj.find_children(descended_from_type=otio.schema.Timeline)] if hasattr(obj, "find_children") \
            else [t for t in obj if isinstance(t, otio.schema.Timeline)]
        if not tls:
            raise ValueError("文件里没有时间线（序列）")
        tl = next((t for t in tls if re.search(r"第\s*\d+\s*版", t.name or "")), tls[0])
        if len(tls) > 1:
            notes.append(f"文件里有 {len(tls)} 条序列，读的是「{tl.name}」")
    fps = fps_hint
    groups: dict[str, list[NClip]] = {}
    marks: list[NMark] = []
    def mname(m) -> str:
        """PR 的标记有「名称」和「注释」两栏，有人只填注释。"""
        c = ((m.metadata or {}).get("fcp_xml") or {}).get("comment") or ""
        if m.name and c and c != m.name:
            return f"{m.name}（{c}）"
        return m.name or c

    for m in tl.tracks.markers:
        r = m.marked_range
        marks.append(NMark(r.start_time.to_seconds(), r.duration.to_seconds(), mname(m), str(m.color)))
    for ti, track in enumerate(tl.tracks):
        if not isinstance(track, otio.schema.Track):
            continue
        key = f"{track.kind}{ti}:{track.name}"
        clips: list[NClip] = []
        for m in track.markers:
            r = m.marked_range
            marks.append(NMark(r.start_time.to_seconds(), r.duration.to_seconds(), mname(m), str(m.color)))
        for i, item in enumerate(track):
            if isinstance(item, otio.schema.Stack) or isinstance(item, otio.schema.Track):
                notes.append(f"「{track.name}」轨上有嵌套序列 / 复合片段，读不进去，当它不存在")
                continue
            if not isinstance(item, otio.schema.Clip):
                continue
            rr = track.range_of_child_at_index(i)
            sr = item.source_range or item.trimmed_range()
            fps = sr.duration.rate or fps
            src_s = sr.start_time.to_seconds()
            mr = item.media_reference
            av = getattr(mr, "available_range", None)
            if av is not None and av.start_time.to_seconds() > 0 and src_s >= av.start_time.to_seconds():
                src_s -= av.start_time.to_seconds()          # 素材自带时间码（比如 01:00:00:00 起）
            name = _media_name(getattr(mr, "target_url", "") or "") or _media_name(item.name or "")
            if fmt == "EDL" and name not in master_names:
                name = _media_name(item.name or "")
            rec_s = rr.start_time.to_seconds()
            clips.append(NClip(rec_s, rec_s + sr.duration.to_seconds(), src_s, src_s + sr.duration.to_seconds(), name))
            for m in item.markers:                            # 挂在片段上的标记：片段时间 → 成片时间
                r = m.marked_range
                t = rec_s + (r.start_time.to_seconds() - sr.start_time.to_seconds())
                if fmt == "EDL":
                    # EDL 的 LOC 时间码：有的软件写素材时间，有的写成片时间；落在哪边的范围里就按哪边算
                    x = r.start_time.to_seconds()
                    s0 = sr.start_time.to_seconds()
                    if not (s0 - 1e-6 <= x <= s0 + sr.duration.to_seconds() + 1e-6) and \
                            rec_s - 1e-6 <= x <= rec_s + sr.duration.to_seconds() + 1e-6:
                        t = x
                marks.append(NMark(t, r.duration.to_seconds(), mname(m), str(m.color)))
        if clips:
            groups[key] = clips
    audio = {k: v for k, v in groups.items() if k.startswith(str(otio.schema.TrackKind.Audio))}
    video = {k: v for k, v in groups.items() if k.startswith(str(otio.schema.TrackKind.Video))}
    use = audio if any(c.media in master_names for cs in audio.values() for c in cs) else (video or audio)
    clips = _pick_dialogue(use, master_names, notes)
    return NTimeline(tl.name or "", fps, fmt, clips, _dedupe_marks(marks), notes)


def _fcpx_time(s: str | None) -> float:
    if not s:
        return 0.0
    s = s.strip()
    if not s.endswith("s"):
        raise ValueError(f"看不懂 FCPXML 时间：{s}")
    body = s[:-1]
    if "/" in body:
        a, b = body.split("/", 1)
        return int(a) / int(b)
    return float(body)


def _read_fcpxml(path: Path, master_names: set[str], fps_hint: float) -> NTimeline:
    import xml.etree.ElementTree as ET

    if path.is_dir():                                    # .fcpxmld 包
        path = path / "Info.fcpxml"
    root = ET.parse(path).getroot()
    notes: list[str] = []
    assets: dict[str, tuple[str, float]] = {}
    formats: dict[str, float] = {}
    for el in root.iter():
        if el.tag == "format" and el.get("frameDuration"):
            formats[el.get("id", "")] = 1 / _fcpx_time(el.get("frameDuration"))
        if el.tag == "asset":
            rep = el.find("media-rep")
            src = rep.get("src") if rep is not None else el.get("src", "")
            assets[el.get("id", "")] = (_media_name(src or el.get("name", "")), _fcpx_time(el.get("start")))
    proj = root.find(".//project")
    seq = root.find(".//sequence")
    if seq is None:
        raise ValueError("FCPXML 里没有 sequence（时间线）")
    spine = seq.find("spine")
    fps = formats.get(seq.get("format", ""), fps_hint)
    name = (proj.get("name") if proj is not None else "") or ""

    lanes: dict[str, list[NClip]] = {}
    marks: list[NMark] = []

    def media_of(el) -> tuple[str, float] | None:
        """片段的素材和「片段起点对应素材第几秒」。asset-clip 直接有 ref；clip 里面套 video / audio。"""
        if el.get("ref") in assets:
            nm, a0 = assets[el.get("ref")]
            return nm, _fcpx_time(el.get("start")) - a0
        for ch in el:
            if ch.tag in ("video", "audio", "asset-clip") and ch.get("ref") in assets and not ch.get("lane"):
                nm, a0 = assets[ch.get("ref")]
                return nm, _fcpx_time(ch.get("start")) + (_fcpx_time(el.get("start")) - _fcpx_time(ch.get("offset"))) - a0
        return None

    def walk(container, base_rec: float, base_local: float, lane: str):
        for el in container:
            tag = el.tag
            if tag in ("transition",):
                continue
            if tag not in ("asset-clip", "clip", "gap", "video", "audio", "ref-clip", "sync-clip", "mc-clip", "title"):
                continue
            rec_s = base_rec + (_fcpx_time(el.get("offset")) - base_local)
            dur = _fcpx_time(el.get("duration"))
            local0 = _fcpx_time(el.get("start"))
            my_lane = el.get("lane") or lane
            if tag in ("ref-clip", "sync-clip", "mc-clip"):
                notes.append(f"有复合 / 同步 / 多机位片段（{tag}），读不进去，当它不存在")
            elif tag in ("asset-clip", "clip", "video", "audio"):
                mo = media_of(el)
                if mo:
                    lanes.setdefault(my_lane, []).append(NClip(rec_s, rec_s + dur, mo[1], mo[1] + dur, mo[0]))
            for m in el.findall("marker") + el.findall("chapter-marker"):
                t = rec_s + (_fcpx_time(m.get("start")) - local0)
                marks.append(NMark(t, _fcpx_time(m.get("duration")), m.get("value", ""), ""))
            # 下挂片段（lane）和 gap 里的东西，时间是这个元素自己的
            if tag in ("asset-clip", "clip", "gap", "video", "audio", "title"):
                walk([c for c in el if c.get("lane")], rec_s, local0, my_lane)

    walk(list(spine), 0.0, 0.0, "0")
    clips = _pick_dialogue({f"lane{k}": v for k, v in lanes.items()}, master_names, notes)
    return NTimeline(name, fps, "FCPXML", clips, _dedupe_marks(marks), notes)


def _dedupe_marks(marks: list[NMark]) -> list[NMark]:
    seen, out = set(), []
    for m in sorted(marks, key=lambda m: m.t):
        k = (m.name, round(m.t, 1))
        if k not in seen:
            seen.add(k)
            out.append(m)
    return out


def read_timeline(path: Path, master_names: set[str], fps_hint: float) -> NTimeline:
    fmt = FORMATS.get(path.suffix.lower())
    if fmt is None:
        raise ValueError(f"认不出这个格式：{path.name}。能读：{'、'.join(sorted(set(FORMATS)))}"
                         "（达芬奇：文件 → 导出 → 时间线；PR：文件 → 导出 → Final Cut Pro XML；Final Cut：文件 → 导出 XML）")
    if fmt == "FCPXML":
        nt = _read_fcpxml(path, master_names, fps_hint)
    else:
        nt = _read_otio(path, fmt, master_names, fps_hint)
    nt.clips.sort(key=lambda c: c.rec_s)
    return nt


# ======================= 2. 落到字上 =======================

@dataclass
class HPiece:
    """人那版里一段连着的对白：成片位置、原素材位置、覆盖的字（全局字序号）。"""
    rec_s: float
    rec_e: float
    src_s: float
    src_e: float
    toks: list[int] = field(default_factory=list)


def to_pieces(clips: list[NClip], idx: Index, fps: float) -> list[HPiece]:
    eps = 1.5 / fps
    merged: list[HPiece] = []
    for c in clips:
        if merged:
            p = merged[-1]
            hole_rec, hole_src = c.rec_s - p.rec_e, c.src_s - p.src_e
            # 首尾相接、原素材也接着（被切成几个片段，比如换机位）；或中间空一截、原素材也正好空这么长（哔声那种静音）
            if abs(hole_rec - hole_src) <= eps and -eps <= hole_rec <= 3.0:
                p.rec_e, p.src_e = c.rec_e, c.src_e
                continue
        merged.append(HPiece(c.rec_s, c.rec_e, c.src_s, c.src_e))
    mids = [(a + b) / 2 for a, b in idx.gtok]
    for p in merged:
        lo = bisect.bisect_left(mids, p.src_s)
        hi = bisect.bisect_left(mids, p.src_e)
        p.toks = list(range(lo, hi))
    return merged


@dataclass
class Readback:
    human_tl: dict
    pieces: list[HPiece]
    changes: list[dict]
    check: dict
    notes: list[str]


def _owners(idx: Index) -> list[tuple[str, int]]:
    out = []
    for s in idx.list:
        for k in range(len(s["tokens"])):
            out.append((s["id"], k))
    return out


def _flat(tl: dict) -> list[str]:
    return [sid for sec in tl["sections"] for sid in sec["items"]]


def _kept_tokens(tl: dict, idx: Index) -> dict[str, set[int]]:
    wc = tl.get("word_cuts") or {}
    out = {}
    for sid in _flat(tl):
        n = len(idx.by_id[sid]["tokens"])
        out[sid] = set(range(n)) - set(wc.get(sid, []))
    return out


def _lcs(a: list[str], b: list[str]) -> set[str]:
    """两串句子编号的最长公共子序列（顺序没变的那些）。"""
    n, m = len(a), len(b)
    if n == 0 or m == 0:
        return set()
    prev = [0] * (m + 1)
    rows = []
    for i in range(n):
        cur = [0] * (m + 1)
        ai = a[i]
        for j in range(m):
            cur[j + 1] = prev[j] + 1 if ai == b[j] else (prev[j + 1] if prev[j + 1] >= cur[j] else cur[j])
        rows.append(cur)
        prev = cur
    keep, i, j = set(), n, m
    while i > 0 and j > 0:
        if a[i - 1] == b[j - 1]:
            keep.add(a[i - 1])
            i, j = i - 1, j - 1
        elif (rows[i - 2][j] if i > 1 else 0) >= rows[i - 1][j - 1]:
            i -= 1
        else:
            j -= 1
    return keep


def _secs(d: float) -> str:
    return f"{d:.1f}" if d < 10 else f"{d:.0f}"


def _short(t: str, n: int = 18) -> str:
    t = t.replace("\n", " ")
    return t if len(t) <= n else t[:n] + "…"


def reconstruct(base: dict, nt: NTimeline, idx: Index, cfg: dict) -> Readback:
    """人那版 → 剪辑台时间线 + 改了什么 + 锁。"""
    from .export import timeline_markers

    fps = float(cfg.get("canvas", {}).get("fps") or nt.fps or 30)
    notes = list(nt.notes)
    pieces = to_pieces(nt.clips, idx, fps)
    owners = _owners(idx)

    # ---- 句子顺序、每句留下的字 ----
    order: list[str] = []
    kept: dict[str, set[int]] = {}
    first_rec: dict[str, float] = {}
    last_sid = None
    for p in pieces:
        if not p.toks:
            notes.append(f"成片 {fmt_t(p.rec_s)} 那段只有停顿没有字（{p.rec_e - p.rec_s:.1f} 秒），剪辑台按留白处理")
            continue
        for g in p.toks:
            sid, k = owners[g]
            if sid in kept and sid != last_sid and k not in kept[sid]:
                notes.append(f"{sid} 在你那版里出现了两次（复制了一段？），只按第一次算")
                continue
            if sid not in kept:
                order.append(sid)
                kept[sid] = set()
                first_rec[sid] = p.rec_s + max(0.0, idx.gtok[g][0] - p.src_s)
            kept[sid].add(k)
            last_sid = sid

    base_order = _flat(base)
    base_kept = _kept_tokens(base, idx)
    base_sec = {sid: si for si, sec in enumerate(base["sections"]) for sid in sec["items"]}
    common_b = [s for s in base_order if s in kept]
    common_h = [s for s in order if s in base_kept]
    stay = _lcs(common_b, common_h)
    moved = [s for s in common_h if s not in stay]
    added = [s for s in order if s not in base_kept]
    deleted = [s for s in base_order if s not in kept]

    # 挪过的句子按人那版里连着的分块
    pos_h = {s: i for i, s in enumerate(order)}
    moved_set = set(moved)
    blocks: list[list[str]] = []
    for s in order:
        if s in moved_set:
            if blocks and pos_h[blocks[-1][-1]] == pos_h[s] - 1:
                blocks[-1].append(s)
            else:
                blocks.append([s])
    in_block = {s for b in blocks for s in b}

    # ---- 段落：没挪的句子留在原来的段；挪过的块整段搬（块占原段八成以上）或并进落脚的那段 ----
    sec_names = [s["name"] for s in base["sections"]]
    whole_block = set()
    for b in blocks:
        si = base_sec.get(b[0])
        if si is not None:
            n_sec = len([x for x in base["sections"][si]["items"] if x in kept])
            if sum(1 for x in b if base_sec.get(x) == si) >= 0.8 * max(1, n_sec):
                whole_block.update(b)
    sections: list[dict] = []
    used: dict[int, int] = {}
    cur_si = None
    for s in order:
        if s in whole_block or (s not in in_block and s in base_sec):
            want = base_sec[s]
        elif s in base_sec and cur_si is None:
            # 挪到片头的一小截：并进紧跟着它的那段（不单独成段，免得原来那段变成「续」）
            nxt = next((x for x in order[pos_h[s]:] if x not in in_block and x in base_sec), None)
            want = base_sec[nxt] if nxt else base_sec[s]
        else:
            want = cur_si if cur_si is not None else (base_sec.get(s, 0) if base["sections"] else 0)
        if want != cur_si or not sections:
            used[want] = used.get(want, 0) + 1
            nm = sec_names[want] if want < len(sec_names) else "加回的片段"
            sections.append({"name": nm + ("（续）" if used[want] > 1 else ""), "items": []})
            cur_si = want
        sections[-1]["items"].append(s)

    word_cuts = {}
    for s, ks in kept.items():
        n = len(idx.by_id[s]["tokens"])
        miss = sorted(set(range(n)) - ks)
        if miss:
            word_cuts[s] = miss
    human = clone(base)
    human["sections"] = sections
    human["word_cuts"] = word_cuts
    human["locks"] = list(base.get("locks") or [])
    human["marks"] = [dict(m) for m in base.get("marks") or []]
    human["trims"] = {"in": dict((base.get("trims") or {}).get("in") or {}),
                      "out": dict((base.get("trims") or {}).get("out") or {})}

    # ---- 包装跟着走：挂在被删掉 / 被挪走那句上的转场、字幕条，挪到原来那段现在的第一句（或下一句还在的） ----
    first_of = {}
    for sec in sections:
        base_name = sec["name"].removesuffix("（续）")
        first_of.setdefault(base_name, sec["items"][0])
    for f in human.get("fx") or []:
        sid = f.get("sid")
        # 只挪转场和字幕条；哔声挂的是那句里的几个字，句子没了就跟着没了，不能挪到别的句子上
        if f.get("kind") not in ("transition", "title") or not sid or sid not in base_sec:
            continue
        si = base_sec[sid]
        was_first = base["sections"][si]["items"][0] == sid
        if sid in kept and not (sid in moved_set and was_first):
            continue
        if was_first and sec_names[si] in first_of:
            f["sid"] = first_of[sec_names[si]]
        else:
            nxt = next((x for x in base_order[base_order.index(sid) + 1:] if x in kept and x not in moved_set), None)
            if nxt:
                f["sid"] = nxt

    # ---- 剪点：字一样、只拖了留白的，按人那版的秒数记下来；重算到逐帧对上 ----
    base_cut = build(base, idx, cfg) if base["sections"] else None
    # 前后句子变了的（删段、挪段、加回的两边）和句内字变了的：它们的剪点变化算在那几处改动里
    touched: set[str] = set()
    pb_ = {x: i for i, x in enumerate(base_order)}
    for x in order:
        i = pos_h[x]
        hp_, hn_ = (order[i - 1] if i > 0 else None), (order[i + 1] if i + 1 < len(order) else None)
        j = pb_.get(x)
        bp_ = base_order[j - 1] if j is not None and j > 0 else None
        bn_ = base_order[j + 1] if j is not None and j + 1 < len(base_order) else None
        if j is None or hp_ != bp_ or hn_ != bn_ or kept[x] != base_kept.get(x):
            touched.add(x)
    trim_changes = _fit_trims(human, pieces, idx, cfg, fps, notes, base_cut, touched)

    # ---- 标记 ----
    hcut = build(human, idx, cfg) if human["sections"] else None
    base_marks = timeline_markers(base_cut, base) if base_cut else []
    mark_changes = _diff_marks(base_marks, nt.marks, human, hcut, idx, fps)

    # ---- 改了什么 ----
    changes: list[dict] = []
    changes += _diff_tokens(base, base_kept, kept, order, deleted, added, set(), base_sec, sec_names, idx, first_rec, base_cut)
    for b in blocks:
        bb = [s for s in b if s in base_kept]
        if not bb:
            continue
        i0, i1 = pos_h[b[0]], pos_h[b[-1]]
        prev = order[i0 - 1] if i0 > 0 else None
        nxt = order[i1 + 1] if i1 + 1 < len(order) else None
        dur = sum(idx.by_id[s]["end"] - idx.by_id[s]["start"] for s in b)
        si = base_sec.get(bb[0])
        where = (f"挪到了 {prev}「{_short(idx.by_id[prev]['text'], 10)}」后面" if prev
                 else f"挪到了片头（{nxt}「{_short(idx.by_id[nxt]['text'], 10)}」前面）")
        rng = b[0] if len(b) == 1 else f"{b[0]}–{b[-1]}"
        changes.append({
            "kind": "挪顺序", "at": first_rec.get(b[0], 0.0),
            "text": f"把「{_short(idx.by_id[b[0]]['text'])}」这一段（{rng}，{len(b)} 句，约 {dur:.0f} 秒，"
                    f"原来在第 {si + 1 if si is not None else '?'} 段「{sec_names[si] if si is not None else ''}」）{where}",
            "lock": {"kind": "order", "sids": list(b), "after": prev, "before": nxt},
        })
    notes += [c["text"] for c in mark_changes if c["kind"] == "注意"]
    changes += trim_changes + [c for c in mark_changes if c["kind"] != "注意"]
    changes.sort(key=lambda c: c.get("at", 0.0))

    # ---- 核对：重算出来的对白剪点 vs 人那版 ----
    check = _verify(human, pieces, idx, cfg, fps)
    return Readback(human, pieces, changes, check, notes)


def _diff_tokens(base, base_kept, kept, order, deleted, added, in_block, base_sec, sec_names, idx, first_rec, base_cut) -> list[dict]:
    """删 / 加回：整句成串的算「删段 / 加回一段」，句子里删几个字或短短一截挨着剪点的算「改出入点」。"""
    changes = []
    base_order = _flat(base)
    pos_b = {s: i for i, s in enumerate(base_order)}

    heads, tails = set(), set()
    for pc in (base_cut.pieces if base_cut else []):
        heads.add(pc.spans[0].sid)
        tails.add(pc.spans[-1].sid)

    # 整句删：按导出那版里的先后连成串
    runs: list[list[str]] = []
    for s in deleted:
        if runs and pos_b[runs[-1][-1]] == pos_b[s] - 1:
            runs[-1].append(s)
        else:
            runs.append([s])
    for r in runs:
        dur = sum(idx.by_id[s]["end"] - idx.by_id[s]["start"] for s in r)
        si = base_sec.get(r[0])
        # 删掉的这串挨着人那版里还留着的句子（同一段、导出那版里前后紧挨）且很短 → 当成拖了出入点
        prev = base_order[pos_b[r[0]] - 1] if pos_b[r[0]] > 0 else None
        nxt = base_order[pos_b[r[-1]] + 1] if pos_b[r[-1]] + 1 < len(base_order) else None
        # 只有挨着导出那版的剪点（片段的头或尾）才算拖出入点；片段中间挖掉一截算删段
        edge = dur < 4.0 and len(r) <= 2 and (r[0] in heads or r[-1] in tails)
        rng = r[0] if len(r) == 1 else f"{r[0]}–{r[-1]}"
        if r[0] in heads and nxt in kept:          # 删掉的是一个片段的开头 → 后一句的入点往后收
            near, side = nxt, "入点往后收"
        elif r[-1] in tails and prev in kept:      # 删掉的是一个片段的结尾 → 前一句的出点往前收
            near, side = prev, "出点往前收"
        else:
            near, side = None, ""
        at = first_rec.get(nxt) if nxt in first_rec else (first_rec.get(prev, 0.0))
        if edge and near:
            words = "".join(idx.by_id[x]["text"] for x in r)
            txt = f"{side}：剪掉了「{_short(words, 30)}」（{rng}，约 {dur:.1f} 秒），挨着 {near}「{_short(idx.by_id[near]['text'], 10)}」"
            kind = "改出入点"
        else:
            txt = (f"删了「{_short(idx.by_id[r[0]]['text'])}」" + (f"到「{_short(idx.by_id[r[-1]]['text'], 12)}」" if len(r) > 1 else "")
                   + f"（{rng}，{len(r)} 句，约 {_secs(dur)} 秒，原来在第 {si + 1 if si is not None else '?'} 段"
                   f"「{sec_names[si] if si is not None else ''}」）")
            kind = "删段"
        changes.append({"kind": kind, "at": at or 0.0, "text": txt, "lock": {"kind": "deleted", "sids": list(r)}})

    # 整句加回（不算挪过的块里的）
    pos_h = {s: i for i, s in enumerate(order)}
    runs = []
    for s in added:
        if s in in_block:
            continue
        if runs and pos_h[runs[-1][-1]] == pos_h[s] - 1:
            runs[-1].append(s)
        else:
            runs.append([s])
    for r in runs:
        dur = sum(idx.by_id[s]["end"] - idx.by_id[s]["start"] for s in r)
        rng = r[0] if len(r) == 1 else f"{r[0]}–{r[-1]}"
        i0, i1 = pos_h[r[0]], pos_h[r[-1]]
        prev = order[i0 - 1] if i0 > 0 else None
        nxt = order[i1 + 1] if i1 + 1 < len(order) else None
        o_prev = idx.order.get(prev, -9) if prev else -9
        o_next = idx.order.get(nxt, -9) if nxt else -9
        if dur < 4.0 and len(r) <= 2 and (idx.order[r[0]] == o_prev + 1 or idx.order[r[-1]] == o_next - 1):
            side = "出点往后拉" if idx.order[r[0]] == o_prev + 1 else "入点往前拉"
            words = "".join(idx.by_id[x]["text"] for x in r)
            kind, txt = "改出入点", f"{side}：加回了「{_short(words, 30)}」（{rng}，约 {dur:.1f} 秒）"
        else:
            kind, txt = "加回", f"加回了「{_short(idx.by_id[r[0]]['text'])}」（{rng}，{len(r)} 句，约 {_secs(dur)} 秒，AI 原来删掉的）"
        changes.append({"kind": kind, "at": first_rec.get(r[0], 0.0), "text": txt, "lock": {"kind": "kept", "sids": list(r)}})

    # 句子里删 / 加回几个字
    for s in order:
        if s not in base_kept:
            continue
        toks = idx.by_id[s]["tokens"]
        gone = sorted(base_kept[s] - kept[s])
        back = sorted(kept[s] - base_kept[s])
        for ks, verb in ((gone, "剪掉"), (back, "加回")):
            if not ks:
                continue
            words = "".join(toks[k][0] for k in ks)
            rest = sorted(kept[s])
            if rest and ks[-1] < rest[0]:
                where = "开头"
                side = "入点往后收" if verb == "剪掉" else "入点往前拉"
            elif rest and ks[0] > rest[-1]:
                where = "结尾"
                side = "出点往前收" if verb == "剪掉" else "出点往后拉"
            else:
                where, side = "中间", "句中剪了一刀" if verb == "剪掉" else "句中补回"
            secs = sum(toks[k][2] - toks[k][1] for k in ks)
            lk = {"kind": "deleted_words" if verb == "剪掉" else "kept_words", "sid": s, "idx": ks}
            changes.append({"kind": "改出入点", "at": first_rec.get(s, 0.0),
                            "text": f"{side}：{s}「{_short(idx.by_id[s]['text'], 14)}」{where}{verb}了「{words}」（约 {secs:.1f} 秒）",
                            "lock": lk})
    return changes


def _piece_key(pc, idx: Index) -> tuple[str, str]:
    a, b = pc.spans[0], pc.spans[-1]
    return f"{a.sid}:{a.g0 - idx.base[a.sid]}", f"{b.sid}:{b.g1 - idx.base[b.sid]}"


def _groups(cut: Cut):
    """剪辑台算出的对白片段，按「成片接着、原素材也接着」并组（段落边界会强制切一刀，但在软件里看就是一段）。"""
    fps = cut.fps
    out: list[list] = []
    for pc in cut.pieces:
        if out:
            last = out[-1][-1]
            a_end = round(last.src_s * fps) + round((last.out_e - last.out_s) * fps)
            if abs(round(pc.src_s * fps) - a_end) <= 1:
                out[-1].append(pc)
                continue
        out.append([pc])
    return out


def _match(cut: Cut, pieces: list[HPiece], idx: Index):
    """剪辑台的片段组和人那版的片段一一对上（按第一个字和最后一个字）。返回 (组头片段, 组尾片段, 人那版片段或 None)。"""
    hp = {(p.toks[0], p.toks[-1]): p for p in pieces if p.toks}
    for grp in _groups(cut):
        g0, g1 = grp[0].spans[0].g0, grp[-1].spans[-1].g1
        yield grp[0], grp[-1], hp.get((g0, g1))


def _fit_trims(human: dict, pieces: list[HPiece], idx: Index, cfg: dict, fps: float, notes: list[str],
               base_cut: Cut | None, touched: set[str]) -> list[dict]:
    """字没变、只拖了留白的剪点：按人那版的秒数记进 trims，重算到逐帧对上。
    剪点两边的字也变了的（拖出入点吃掉 / 加回了字），trims 照记（这样逐帧对得上），但不单独算一处「留白」。"""
    if not human["sections"]:
        return []
    t_in, t_out = human["trims"]["in"], human["trims"]["out"]
    before_in, before_out = dict(t_in), dict(t_out)
    for _ in range(3):
        cut = build(human, idx, cfg)
        changed = False
        for pa, pb, hp in _match(cut, pieces, idx):
            if hp is None:
                continue
            ka, kb = _piece_key(pa, idx)[0], _piece_key(pb, idx)[1]
            a_cut, b_cut = round(pa.src_s * fps), round(pb.src_s * fps) + round((pb.out_e - pb.out_s) * fps)
            a_h, b_h = round(hp.src_s * fps), round(hp.src_e * fps)
            if a_cut != a_h:
                t_in[ka] = a_h / fps
                changed = True
            if b_cut != b_h:
                t_out[kb] = b_h / fps
                changed = True
        if not changed:
            break
    unmatched = 0
    cut = build(human, idx, cfg)
    for _, _, hp in _match(cut, pieces, idx):
        if hp is None:
            unmatched += 1
    if unmatched:
        notes.append(f"有 {unmatched} 个剪点剪辑台表示不了（比如在一句话中间的停顿里剪了一刀），读回后按剪辑台的规则留白")
    # 导出那版里每个剪点在第几帧（人在软件里一开始看到的样子）
    base_edges: dict[str, dict[str, int]] = {"in": {}, "out": {}}
    if base_cut:
        for grp in _groups(base_cut):
            pa, pb = grp[0], grp[-1]
            base_edges["in"][_piece_key(pa, idx)[0]] = round(pa.src_s * fps)
            base_edges["out"][_piece_key(pb, idx)[1]] = round(pb.src_s * fps) + round((pb.out_e - pb.out_s) * fps)
    out = []
    for side, cur, old in (("in", t_in, before_in), ("out", t_out, before_out)):
        for k, v in cur.items():
            if k in old and abs(old[k] - v) < 0.5 / fps:
                continue
            # 只报：导出那版就有这个剪点、两边的句子没换、人把它拖动了 2 帧以上
            # （别的剪点为了逐帧对上也记进 trims，但那是删段 / 挪段的连带，不单算一处）
            if k not in base_edges[side] or k.split(":")[0] in touched:
                continue
            if abs(base_edges[side][k] - round(v * fps)) <= 1:
                continue
            sid, tk = k.split(":")
            tok = idx.by_id[sid]["tokens"][int(tk)]
            # 和剪辑台自己会留的比，差多少
            ref = tok[1] if side == "in" else tok[2]
            gap = (ref - v) if side == "in" else (v - ref)
            word = tok[0]
            txt = (f"只动了留白：{sid}「{_short(idx.by_id[sid]['text'], 12)}」" +
                   (f"入点在「{word}」前面留 {gap:.2f} 秒" if side == "in" else f"出点在「{word}」后面留 {gap:.2f} 秒"))
            out.append({"kind": "留白", "key": k, "side": side, "secs": v, "text": txt,
                        "lock": {"kind": "trim", "side": side, "key": k, "value": v}})
    # 留白改动按位置排：用人那版里这句的位置
    cut = build(human, idx, cfg)
    pos = {}
    for pc in cut.pieces:
        ka, kb = _piece_key(pc, idx)
        pos[("in", ka)] = pc.out_s
        pos[("out", kb)] = pc.out_e
    for c in out:
        c["at"] = pos.get((c["side"], c["key"]), 0.0)
    return out


def _diff_marks(base_marks, hmarks: list[NMark], human: dict, hcut: Cut | None, idx: Index, fps: float) -> list[dict]:
    from .timeline import out_sentences

    out = []
    bnames = {}
    for name, t, d, color in base_marks:
        bnames.setdefault(name, []).append(t)
    hnames = {}
    for m in hmarks:
        hnames.setdefault(m.name, []).append(m)
    if bnames and not any(n in hnames for n in bnames):
        # 文件里一个原来的标记都没有：多半是导出时没带标记（EDL、或者导出设置没勾），不当成人删了
        return [{"kind": "注意", "text": "这个文件里没有原来的标记（导出时没带），段落和字幕条按原样保留", "lock": None, "at": 0.0}] + \
            _add_marks([m for m in hmarks], human, hcut, idx)
    removed = [n for n in bnames if n not in hnames]
    new = [m for m in hmarks if m.name not in bnames]
    fx = human.get("fx") or []
    used_new = set()
    for n in removed:
        mm = re.match(r"【(标题|人名条|金句|章节)】(.*)", n)
        if mm:
            style, text = mm.group(1), mm.group(2)
            # 同一位置附近换了一个同类标记 → 当成改字
            cands = [m for m in new if id(m) not in used_new and m.name.startswith(f"【{style}】")
                     and abs(m.t - bnames[n][0]) < 60]
            near = min(cands, key=lambda m: abs(m.t - bnames[n][0])) if cands else None
            f = next((f for f in fx if f["kind"] == "title" and f.get("style", "标题") == style
                      and f["text"].replace("\n", " / ") == text), None)
            if near and f:
                used_new.add(id(near))
                newtext = near.name[len(style) + 2:]
                f["text"] = newtext.replace(" / ", "\n")
                out.append({"kind": "标记", "at": near.t, "text": f"把{style}「{_short(text)}」改成了「{_short(newtext)}」",
                            "lock": {"kind": "title_text", "text": f["text"]}})
            elif f:
                fx.remove(f)
                out.append({"kind": "标记", "at": bnames[n][0], "text": f"删了{style}「{_short(text)}」（剪映草稿里也跟着去掉）",
                            "lock": {"kind": "title_removed", "text": f["text"]}})
        elif n.startswith("【段落】"):
            continue                       # 段落标记只是提示，跟着段落自己生成，删了不算人改
        else:
            human["marks"] = [m for m in human.get("marks") or [] if m["name"] != n]
            out.append({"kind": "标记", "at": bnames[n][0], "text": f"删了标记「{_short(n)}」", "lock": None})
    return out + _add_marks([m for m in new if id(m) not in used_new], human, hcut, idx)


def _add_marks(new: list[NMark], human: dict, hcut: Cut | None, idx: Index) -> list[dict]:
    from .fx import sentence_start
    from .timeline import out_sentences

    out = []
    for m in new:
        if hcut is None or not m.name:
            continue
        ids = out_sentences(hcut, m.t, None)
        if not ids:
            continue
        sid = ids[0]
        t0 = sentence_start(hcut, sid) or 0.0
        human.setdefault("marks", []).append({"sid": sid, "offset": round(m.t - t0, 3), "dur": round(m.dur, 3),
                                              "name": m.name, "color": m.color or "RED", "by": "人"})
        out.append({"kind": "标记", "at": m.t,
                    "text": f"加了标记「{_short(m.name, 30)}」，在 {sid}「{_short(idx.by_id[sid]['text'], 12)}」那里（之后跟着这句走）",
                    "lock": {"kind": "mark", "name": m.name, "sid": sid}})
    return out


def _verify(human: dict, pieces: list[HPiece], idx: Index, cfg: dict, fps: float) -> dict:
    """重算出来的对白片段和人那版逐个比：成片位置、原素材入出点，差几帧。"""
    if not human["sections"]:
        return {"pieces": 0, "matched": 0, "max_frames": 0, "duration_human": 0.0, "duration_rebuilt": 0.0}
    cut = build(human, idx, cfg)
    hp = [p for p in pieces if p.toks]
    worst, matched = 0, 0
    groups = 0
    for pa, pb, p in _match(cut, hp, idx):
        groups += 1
        if p is None:
            continue
        matched += 1
        d = max(abs(round(pa.src_s * fps) - round(p.src_s * fps)),
                abs(round(pb.src_s * fps) + round((pb.out_e - pb.out_s) * fps) - round(p.src_e * fps)))
        worst = max(worst, d)
    dur_h = max((p.rec_e for p in hp), default=0.0)
    return {"pieces": len(hp), "rebuilt": groups, "matched": matched, "max_frames": worst,
            "duration_human": dur_h, "duration_rebuilt": cut.duration}


# ======================= 3. 合进版本记录 =======================

def guess_base(name: str) -> int | None:
    m = re.search(r"第\s*(\d+)\s*版", name or "")
    return int(m.group(1)) if m else None


def add_locks(tl: dict, changes: list[dict], source: str) -> list[dict]:
    locks = tl.setdefault("locks", [])
    nid = max([l["id"] for l in locks] or [0]) + 1
    for c in changes:
        lk = c.get("lock")
        if not lk:
            continue
        lk = dict(lk, id=nid, desc=c["text"], src=source)
        locks.append(lk)
        c["lock_id"] = nid
        nid += 1
    return locks


def merge_onto(head: dict, base: dict, human: dict, changes: list[dict], idx: Index) -> tuple[dict, list[str]]:
    """导出之后 AI 又改过几版：把人改的那几处重放到最新版上。对不上的列出来。"""
    out = clone(head)
    conflicts: list[str] = []
    wc = out.setdefault("word_cuts", {})

    def remove(sid):
        loc = locate(out, sid)
        if loc:
            out["sections"][loc[0]]["items"].remove(sid)

    def insert_block(sids: list[str], after: str | None, before: str | None, why: str):
        for s in sids:
            remove(s)
        loc = locate(out, after) if after else None
        if loc:
            out["sections"][loc[0]]["items"][loc[1] + 1:loc[1] + 1] = sids
            return
        loc = locate(out, before) if before else None
        if loc:
            out["sections"][loc[0]]["items"][loc[1]:loc[1]] = sids
            return
        if not out["sections"]:
            out["sections"].append({"name": "人加回的", "items": []})
        out["sections"][-1]["items"].extend(sids)
        conflicts.append(f"{why}：落脚的那句在最新版里已经没了，先放到片尾")

    order_h = _flat(human)
    for c in changes:
        lk = c.get("lock") or {}
        k = lk.get("kind")
        if k == "deleted":
            for s in lk["sids"]:
                remove(s)
        elif k == "deleted_words":
            if locate(out, lk["sid"]):
                cur = set(wc.get(lk["sid"], [])) | set(lk["idx"])
                wc[lk["sid"]] = sorted(cur)
        elif k == "kept_words":
            if lk["sid"] in wc:
                wc[lk["sid"]] = [i for i in wc[lk["sid"]] if i not in lk["idx"]]
                if not wc[lk["sid"]]:
                    del wc[lk["sid"]]
            if not locate(out, lk["sid"]):
                conflicts.append(f"{lk['sid']} 在最新版里整句被删了，人加回的字没法单独放回")
        elif k in ("kept", "order"):
            sids = lk["sids"]
            i0 = order_h.index(sids[0])
            after = order_h[i0 - 1] if i0 > 0 else None
            i1 = order_h.index(sids[-1])
            before = order_h[i1 + 1] if i1 + 1 < len(order_h) else None
            insert_block(sids, after, before, c["text"][:30])
    out["sections"] = [s for s in out["sections"] if s["items"]]
    tr = out.setdefault("trims", {"in": {}, "out": {}})
    for side in ("in", "out"):
        tr.setdefault(side, {}).update((human.get("trims") or {}).get(side) or {})
    have = {(m["name"], m["sid"]) for m in out.get("marks") or []}
    for m in human.get("marks") or []:
        if (m["name"], m["sid"]) not in have:
            out.setdefault("marks", []).append(m)
    # 标题改字 / 删标题
    for c in changes:
        lk = c.get("lock") or {}
        if lk.get("kind") == "title_removed":
            out["fx"] = [f for f in out.get("fx") or [] if not (f["kind"] == "title" and f["text"] == lk["text"])]
    hf = [f for f in human.get("fx") or [] if f["kind"] == "title"]
    for f in out.get("fx") or []:
        if f["kind"] == "title":
            g = next((g for g in hf if g["sid"] == f["sid"] and g.get("style") == f.get("style")), None)
            if g and g["text"] != f["text"]:
                f["text"] = g["text"]
    return out, conflicts


# ======================= 4. 锁 =======================

def check_locks(tl: dict, idx: Index) -> list[str]:
    """查这条时间线有没有盖掉人改过的地方。返回违反的那几条（人话）。"""
    locks = tl.get("locks") or []
    if not locks:
        return []
    flat = _flat(tl)
    pos = {s: i for i, s in enumerate(flat)}
    wc = {k: set(v) for k, v in (tl.get("word_cuts") or {}).items()}
    bad = []
    for lk in locks:
        k = lk.get("kind")
        why = None
        if k == "deleted":
            back = [s for s in lk["sids"] if s in pos]
            if back:
                why = f"把人删掉的 {back[0]}{'…' if len(back) > 1 else ''} 加回来了"
        elif k == "deleted_words":
            if lk["sid"] in pos and not set(lk["idx"]) <= wc.get(lk["sid"], set()):
                why = f"把人剪掉的 {lk['sid']} 里的字加回来了"
        elif k == "kept":
            gone = [s for s in lk["sids"] if s not in pos]
            if gone:
                why = f"删了人加回的 {gone[0]}"
        elif k == "kept_words":
            if lk["sid"] not in pos or set(lk["idx"]) & wc.get(lk["sid"], set()):
                why = f"删了人加回的 {lk['sid']} 里的字"
        elif k == "order":
            sids = [s for s in lk["sids"] if s in pos]
            if len(sids) < len(lk["sids"]):
                why = f"删了人挪过的那段（{lk['sids'][0]}…）"
            else:
                a, b = lk.get("after"), lk.get("before")
                if a is None and pos[sids[0]] != 0:
                    why = f"把人挪到片头的 {sids[0]}… 挪走了（现在不在最前面）"
                elif b is None and pos[sids[-1]] != len(flat) - 1:
                    why = f"把人挪到片尾的 {sids[0]}… 挪走了（现在不在最后）"
                elif a in pos and pos[a] > pos[sids[0]]:
                    why = f"把人挪过的 {sids[0]}… 挪回 {a} 前面去了"
                elif b in pos and pos[b] < pos[sids[-1]]:
                    why = f"把人挪过的 {sids[0]}… 挪到 {b} 后面去了"
        elif k == "trim":
            cur = ((tl.get("trims") or {}).get(lk["side"]) or {}).get(lk["key"])
            if cur is None or abs(cur - lk["value"]) > 1e-3:
                why = f"改了人拖过的剪点（{lk['key']}）"
        elif k == "mark":
            m = next((m for m in tl.get("marks") or [] if m["name"] == lk["name"]), None)
            if m is None:
                why = f"删了人加的标记「{_short(lk['name'])}」"
            elif m["sid"] not in pos:
                why = f"删了人加的标记「{_short(lk['name'])}」挂着的那句 {m['sid']}"
        elif k == "title_removed":
            if any(f["kind"] == "title" and f["text"] == lk["text"] for f in tl.get("fx") or []):
                why = f"把人删掉的字幕条「{_short(lk['text'])}」加回来了"
        elif k == "title_text":
            if not any(f["kind"] == "title" and f["text"] == lk["text"] for f in tl.get("fx") or []):
                why = f"改掉了人改过的字「{_short(lk['text'])}」"
        if why:
            bad.append(f"第 {lk['id']} 处人改（{_short(lk.get('desc', ''), 40)}）：{why}")
    return bad


def report_md(proj_name: str, src: Path, nt: NTimeline, base_v: int, new_v: int | None, rb: Readback,
              conflicts: list[str], merged_onto: int | None) -> str:
    kinds = {}
    for c in rb.changes:
        kinds[c["kind"]] = kinds.get(c["kind"], 0) + 1
    lines = [f"# 人改了什么 · {proj_name}", "",
             f"- 读的文件：{src.name}（{nt.fmt}，序列名「{nt.name}」）",
             f"- 从第 {base_v} 版改的" + (f"；导出之后 AI 又改到第 {merged_onto} 版，人改的已经重放到最新版上" if merged_onto else ""),
             f"- 存成：第 {new_v} 版" if new_v else "- 只看了，没存（--dry）",
             f"- 一共 {len(rb.changes)} 处：" + "，".join(f"{k} {v}" for k, v in kinds.items()), "",
             "| # | 在你那版的位置 | 改了什么 | 锁 |", "|---|---|---|---|"]
    for i, c in enumerate(rb.changes, 1):
        lines.append(f"| {i} | {fmt_t(c.get('at', 0.0))} | {c['text']} | {('第 ' + str(c['lock_id']) + ' 号') if c.get('lock_id') else '—'} |")
    ck = rb.check
    lines += ["", "## 核对", "",
              f"- 你那版对白 {ck['pieces']} 段，剪辑台重算出 {ck.get('rebuilt', 0)} 段，对上 {ck['matched']} 段，剪点最多差 {ck['max_frames']} 帧",
              f"- 成片长：你那版对白合计 {fmt_t(ck['duration_human'])}，剪辑台重算 {fmt_t(ck['duration_rebuilt'])}"]
    if conflicts:
        lines += ["", "## 重放到最新版时对不上的", ""] + [f"- {x}" for x in conflicts]
    if rb.notes:
        lines += ["", "## 读的时候注意到的", ""] + [f"- {x}" for x in dict.fromkeys(rb.notes)]
    lines += ["", "## 之后", "",
              "- 上面带锁号的地方，AI 之后改片子时不会盖掉；它要是非改不可，会先停下来问你。",
              "- 你要放开某一处：跟 AI 说「第 N 处可以动了」（它会跑 talkcut unlock N）。",
              "- 读不回来的：调色、特效、字幕样式、别的轨上加的空镜和音乐（只读对白轨和标记）。"]
    return "\n".join(lines) + "\n"
