"""时间线：从「留哪些句子、按什么顺序」算出真正的剪辑结果。

时间线（存在 版本/NNNN.json 的 timeline 字段）只记人能看懂的决定：
    sections      段落列表，每段 {"name": 段名, "items": [句子编号…]}，顺序就是成片顺序
    word_cuts     句内删字 {句子编号: [字序号…]}（去口癖、删半句）
    cam_override  手动指定机位 {句子编号: 机位名}
    trims         人在达芬奇 / PR 里拖过的剪点 {"in"/"out": {"句子:字序号": 原素材秒}}（talkcut import 写）
    marks         人在软件里加的标记 [{sid, offset, dur, name, color}]（跟着句子走）
    locks         人改过、AI 不许盖掉的地方（talkcut import 写，talkcut unlock 解）
    settings      气口、留白、最短镜头、字幕等参数（见 project.DEFAULT_SETTINGS）

build() 把它算成：
    pieces  音频片段：一段段从主音轨上截下来的原素材时间，拼起来就是成片的声音
    shots   镜头：成片上每一段用哪个机位
    atoms   视频小段 = 镜头 × 音频片段，生成剪映草稿和渲染 mp4 都用它
所有成片时间都对齐到帧，长片不会音画漂移。
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field

from .project import DEFAULT_SETTINGS


@dataclass
class Span:
    sid: str
    spk: str
    s: float          # 原素材时间（主音轨）
    e: float
    sec: int          # 第几段（0 起）
    g0: int           # 全局字序号（判断原素材里是不是紧挨着）
    g1: int
    out_s: float = 0.0
    out_e: float = 0.0


@dataclass
class Piece:
    src_s: float
    src_e: float
    spans: list[Span] = field(default_factory=list)
    out_s: float = 0.0
    out_e: float = 0.0


@dataclass
class Shot:
    out_s: float
    out_e: float
    camera: str
    forced: bool = False
    sid: str = ""


@dataclass
class Atom:
    out_s: float
    out_e: float
    camera: str
    src_s: float      # 主音轨时间；机位时间 = src_s + 机位偏移


@dataclass
class Cut:
    pieces: list[Piece]
    shots: list[Shot]
    atoms: list[Atom]
    fps: float
    duration: float
    section_ranges: list[tuple[float, float]]


class Index:
    """句子表的索引：编号 → 句子、原素材顺序、全局字序号。"""

    def __init__(self, sentences: list[dict]):
        self.list = sentences
        self.by_id = {s["id"]: s for s in sentences}
        self.order = {s["id"]: i for i, s in enumerate(sentences)}
        self.base: dict[str, int] = {}
        g = 0
        self.gtok: list[tuple[float, float]] = []
        for s in sentences:
            self.base[s["id"]] = g
            for _, a, b in s["tokens"]:
                self.gtok.append((a, b))
            g += len(s["tokens"])

    def norm_id(self, x: str) -> str:
        m = re.fullmatch(r"[Ss](\d+)", x.strip())
        if not m:
            raise ValueError(f"看不懂句子编号：{x}")
        sid = f"S{int(m.group(1)):04d}"
        if sid not in self.by_id:
            raise ValueError(f"没有这句：{sid}（全片只有 S0001–{self.list[-1]['id']}）")
        return sid

    def between(self, a: str, b: str) -> list[str]:
        ia, ib = self.order[a], self.order[b]
        if ia > ib:
            ia, ib = ib, ia
        return [s["id"] for s in self.list[ia:ib + 1]]

    def at_source(self, t: float) -> str:
        best = min(self.list, key=lambda s: 0 if s["start"] <= t <= s["end"] else min(abs(s["start"] - t), abs(s["end"] - t)))
        return best["id"]


def empty_timeline() -> dict:
    return {"sections": [], "word_cuts": {}, "cam_override": {}, "fx": [], "settings": dict(DEFAULT_SETTINGS)}


def settings_of(tl: dict) -> dict:
    s = dict(DEFAULT_SETTINGS)
    s.update(tl.get("settings") or {})
    return s


def build(tl: dict, idx: Index, cfg: dict) -> Cut:
    st = settings_of(tl)
    fps = float(cfg.get("canvas", {}).get("fps") or 30)
    cams = cfg.get("cameras", {})
    default_cam = next(iter(cams), "A")
    spk_cam = {k: (v.get("camera") or default_cam) for k, v in cfg.get("speakers", {}).items()}
    cuts = {k: set(v) for k, v in (tl.get("word_cuts") or {}).items()}
    over = tl.get("cam_override") or {}

    # 1) 句子 → 保留下来的连续字串（span）
    spans: list[Span] = []
    for si, sec in enumerate(tl["sections"]):
        for sid in sec["items"]:
            s = idx.by_id[sid]
            toks = s["tokens"]
            cut = cuts.get(sid, set())
            k = 0
            while k < len(toks):
                if k in cut:
                    k += 1
                    continue
                j = k
                while j + 1 < len(toks) and (j + 1) not in cut:
                    j += 1
                g = idx.base[sid]
                spans.append(Span(sid, s["spk"], toks[k][1], toks[j][2], si, g + k, g + j))
                k = j + 1

    # 2) span → 音频片段（原素材里紧挨着的并成一片，停顿太长的压短）
    pieces: list[Piece] = []
    gt = idx.gtok
    half = st["max_pause"] / 2

    # 段间留口气：段尾那句往后多留、下一段第一句往前多留，都只用原素材里真实的停顿（碰到别的字就停）
    gap = float(st.get("section_gap") or 0)
    sec_last = {i for i in range(len(spans) - 1) if spans[i].sec != spans[i + 1].sec} if gap > 0 else set()
    sec_first = {i + 1 for i in sec_last}

    def head(sp: Span, want: float = 0.0) -> float:
        t = sp.s - max(st["pad_in"], want)
        if sp.g0 > 0:
            prev_end = gt[sp.g0 - 1][1]
            if prev_end <= sp.s:
                t = max(t, prev_end + 0.01)      # 别把前面没留的那个字带进来
        return max(0.0, min(t, sp.s))

    def tail(sp: Span, want: float = 0.0) -> float:
        nxt = gt[sp.g1 + 1][0] if sp.g1 + 1 < len(gt) else sp.e + 10
        return min(sp.e + max(st["pad_out"], want), max(nxt - 0.01, sp.e))

    # 加了转场的句子前面必须是剪点（转场挂在前一个画面片段上）
    # 推镜头、局部调节的范围两头也必须是剪点（关键帧挂在画面片段上）
    breaks = {f["sid"] for f in (tl.get("fx") or []) if f.get("kind") == "transition"}
    breaks_after: set[str] = set()
    for f in tl.get("fx") or []:
        if f.get("kind") in ("zoom", "grade") and isinstance(f.get("ids"), list) and f["ids"]:
            breaks.add(f["ids"][0])
            breaks_after.add(f["ids"][-1])
    seen_break: set[str] = set()
    prev_sid = None
    for i, sp in enumerate(spans):
        force_cut = (sp.sid in breaks and sp.sid not in seen_break) or (prev_sid in breaks_after and sp.sid != prev_sid) \
            or i in sec_first
        prev_sid = sp.sid
        if sp.sid in breaks:
            seen_break.add(sp.sid)
        t_want = gap * 0.6 if i in sec_last else 0.0
        if pieces and not force_cut:
            pc = pieces[-1]
            last = pc.spans[-1]
            if sp.g0 == last.g1 + 1:          # 原素材里紧挨着
                g = sp.s - last.e
                if g <= st["max_pause"]:
                    pc.spans.append(sp)
                    pc.src_e = tail(sp, t_want)
                    continue
                pc.src_e = last.e + half
                pieces.append(Piece(max(sp.s - half, 0.0), tail(sp, t_want), [sp]))
                continue
        if i in sec_first:                    # 段尾没留够的，这里往前补
            got = pieces[-1].src_e - spans[i - 1].e if pieces else 0.0
            pieces.append(Piece(head(sp, max(st["pad_in"], gap - got)), tail(sp, t_want), [sp]))
            continue
        pieces.append(Piece(head(sp), tail(sp, t_want), [sp]))

    # 2b) 人在达芬奇 / PR 里拖过的剪点（talkcut import 读回来的），按原素材秒数覆盖
    #     键是「句子:字序号」：in 按片段第一个字，out 按片段最后一个字；剪点挪了位置就不再起作用
    trims = tl.get("trims") or {}
    t_in, t_out = trims.get("in") or {}, trims.get("out") or {}
    if t_in or t_out:
        for pc in pieces:
            a, b = pc.spans[0], pc.spans[-1]
            ka, kb = f"{a.sid}:{a.g0 - idx.base[a.sid]}", f"{b.sid}:{b.g1 - idx.base[b.sid]}"
            if ka in t_in:
                pc.src_s = max(0.0, float(t_in[ka]))
            if kb in t_out:
                pc.src_e = float(t_out[kb])
            if pc.src_e <= pc.src_s:
                pc.src_e = pc.src_s + 1 / fps

    # 3) 对齐到帧，算成片时间
    frame = 0
    for pc in pieces:
        n = max(1, round((pc.src_e - pc.src_s) * fps))
        pc.src_e = pc.src_s + n / fps
        pc.out_s = frame / fps
        frame += n
        pc.out_e = frame / fps
        for sp in pc.spans:
            sp.out_s = max(pc.out_s, pc.out_s + (sp.s - pc.src_s))
            sp.out_e = max(sp.out_s, min(pc.out_e, pc.out_s + (sp.e - pc.src_s)))
    duration = frame / fps

    # 4) 镜头：谁说话切谁的机位；短插话不切；手动指定的保留
    def cam_of(sp: Span) -> tuple[str, bool]:
        if sp.sid in over:
            return over[sp.sid], True
        return spk_cam.get(sp.spk, default_cam), False

    shots: list[Shot] = []
    prev: Span | None = None
    prev_piece = -1
    flat = [(pi, sp) for pi, pc in enumerate(pieces) for sp in pc.spans]
    for pi, sp in flat:
        cam, forced = cam_of(sp)
        if not shots:
            shots.append(Shot(0.0, duration, cam, forced, sp.sid))
        elif cam != shots[-1].camera or forced != shots[-1].forced:
            if pi != prev_piece:
                t = pieces[pi].out_s                       # 本来就是剪点，就在剪点换
            else:
                t = max(prev.out_e, sp.out_s - st["switch_lead"])
            shots[-1].out_e = t
            shots.append(Shot(t, duration, cam, forced, sp.sid))
        prev, prev_piece = sp, pi
    if shots:
        shots[-1].out_e = duration

    # 短镜头并进前一个（手动指定的不动）
    changed = True
    while changed and len(shots) > 1:
        changed = False
        for i, sh in enumerate(shots):
            if sh.forced or sh.out_e - sh.out_s >= st["min_shot"]:
                continue
            j = i - 1 if i > 0 else i + 1
            if shots[j].forced and i + 1 < len(shots) and not shots[i + 1].forced:
                j = i + 1
            if shots[j].forced:
                continue
            a, b = shots[min(i, j)], shots[max(i, j)]
            merged = Shot(a.out_s, b.out_e, shots[j].camera, False, a.sid)
            shots[min(i, j):max(i, j) + 1] = [merged]
            changed = True
            break
        # 相邻同机位合并
        k = 1
        while k < len(shots):
            if shots[k].camera == shots[k - 1].camera and shots[k].forced == shots[k - 1].forced:
                shots[k - 1].out_e = shots[k].out_e
                del shots[k]
                changed = True
            else:
                k += 1

    # 单人长镜头穿插全景
    wide, wmax = st.get("wide_camera"), float(st.get("wide_max_shot") or 0)
    if wide and wmax > 0 and wide in cams:
        starts = sorted({round(sp.out_s, 3) for _, sp in flat})
        new: list[Shot] = []
        for sh in shots:
            if sh.forced or sh.camera == wide or sh.out_e - sh.out_s <= wmax:
                new.append(sh)
                continue
            t0, cur, use_wide = sh.out_s, sh.out_s, False
            bounds = [t for t in starts if sh.out_s + st["min_shot"] < t < sh.out_e - st["min_shot"]]
            for t in bounds:
                limit = wmax * (0.35 if use_wide else 1.0)   # 全景插一小会儿就回来
                if t - t0 >= limit:
                    new.append(Shot(t0, t, wide if use_wide else sh.camera, False, sh.sid))
                    t0, use_wide = t, not use_wide
            new.append(Shot(t0, sh.out_e, wide if use_wide else sh.camera, False, sh.sid))
        shots = new

    for sh in shots:
        sh.out_s = round(sh.out_s * fps) / fps
        sh.out_e = round(sh.out_e * fps) / fps
    shots = [sh for sh in shots if sh.out_e > sh.out_s]

    # 5) atoms = 镜头 × 音频片段
    atoms: list[Atom] = []
    si = 0
    for pc in pieces:
        t = pc.out_s
        while t < pc.out_e - 1e-6 and si < len(shots):
            sh = shots[si]
            if sh.out_e <= t + 1e-6:
                si += 1
                continue
            e = min(sh.out_e, pc.out_e)
            atoms.append(Atom(t, e, sh.camera, pc.src_s + (t - pc.out_s)))
            t = e
            if sh.out_e <= e + 1e-6:
                si += 1

    sec_ranges: list[tuple[float, float]] = []
    for si_, _ in enumerate(tl["sections"]):
        ss = [sp for _, sp in flat if sp.sec == si_]
        sec_ranges.append((ss[0].out_s, ss[-1].out_e) if ss else (0.0, 0.0))
    return Cut(pieces, shots, atoms, fps, duration, sec_ranges)


# ---------------- 指代：把人话里的位置换成句子编号 ----------------

def parse_time(x: str) -> float:
    x = x.strip()
    parts = [float(p) for p in x.split(":")]
    t = 0.0
    for p in parts:
        t = t * 60 + p
    return t


def section_index(tl: dict, ref: str) -> int:
    ref = ref.strip()
    m = re.fullmatch(r"(?:段|P|p)(\d+)", ref)
    if m:
        i = int(m.group(1)) - 1
        if not 0 <= i < len(tl["sections"]):
            raise ValueError(f"没有第 {i + 1} 段（现在一共 {len(tl['sections'])} 段）")
        return i
    m = re.fullmatch(r"段[:：](.+)", ref)
    if m:
        name = m.group(1)
        hits = [i for i, s in enumerate(tl["sections"]) if s["name"] == name] or \
               [i for i, s in enumerate(tl["sections"]) if name in s["name"]]
        if len(hits) != 1:
            raise ValueError(f"段名「{name}」对不上唯一一段：{[tl['sections'][i]['name'] for i in hits] or '没找到'}")
        return hits[0]
    raise ValueError(f"不是段落写法：{ref}")


def is_section_ref(ref: str) -> bool:
    return bool(re.fullmatch(r"(?:段|P|p)\d+|段[:：].+", ref.strip()))


def resolve(ref: str, tl: dict, idx: Index, cut: Cut | None) -> dict:
    """把一个指代解析成 {"kind": "sentences"|"words"|"section", …}。

    写法：
      S12 / S0012            一句
      S12-S30                原素材里从 S12 到 S30 的所有句子
      S12:3-5 / S12:3        S12 句里第 3–5 个字（从 0 数，talkcut show S12 --tokens 可以看字序号）
      段2 / P2 / 段:创业      一整段
      @03:12                 成片 3 分 12 秒那句（剪映播放头的时间）
      @03:12-@04:20          成片这段时间里的所有句子
      src@1:02:03            原素材 1 小时 2 分 3 秒那句
    """
    ref = ref.strip()
    if is_section_ref(ref):
        return {"kind": "section", "index": section_index(tl, ref)}
    m = re.fullmatch(r"([Ss]\d+):(\d+)(?:-(\d+))?", ref)
    if m:
        sid = idx.norm_id(m.group(1))
        a = int(m.group(2))
        b = int(m.group(3)) if m.group(3) else a
        n = len(idx.by_id[sid]["tokens"])
        if not (0 <= a <= b < n):
            raise ValueError(f"{sid} 只有 {n} 个字（0–{n - 1}）")
        return {"kind": "words", "sid": sid, "idx": list(range(a, b + 1))}
    m = re.fullmatch(r"([Ss]\d+)\s*[-~–]\s*([Ss]\d+)", ref)
    if m:
        return {"kind": "sentences", "ids": idx.between(idx.norm_id(m.group(1)), idx.norm_id(m.group(2)))}
    if re.fullmatch(r"[Ss]\d+", ref):
        return {"kind": "sentences", "ids": [idx.norm_id(ref)]}
    m = re.fullmatch(r"src@([\d:.]+)(?:\s*-\s*src@([\d:.]+))?", ref)
    if m:
        a = idx.at_source(parse_time(m.group(1)))
        b = idx.at_source(parse_time(m.group(2))) if m.group(2) else a
        return {"kind": "sentences", "ids": idx.between(a, b)}
    m = re.fullmatch(r"@([\d:.]+)(?:\s*-\s*@?([\d:.]+))?", ref)
    if m:
        if cut is None:
            raise ValueError("时间线是空的，不能用成片时间指代")
        t0 = parse_time(m.group(1))
        t1 = parse_time(m.group(2)) if m.group(2) else None
        ids = out_sentences(cut, t0, t1)
        if not ids:
            raise ValueError(f"成片 {m.group(0)} 那里没有句子（成片一共 {cut.duration:.1f} 秒）")
        return {"kind": "sentences", "ids": ids}
    raise ValueError(f"看不懂这个位置：{ref}")


def out_sentences(cut: Cut, t0: float, t1: float | None) -> list[str]:
    spans = [sp for pc in cut.pieces for sp in pc.spans]
    if t1 is None:
        if not spans:
            return []
        hit = [sp for sp in spans if sp.out_s - 0.05 <= t0 <= sp.out_e + 0.05]
        sp = hit[0] if hit else min(spans, key=lambda sp: min(abs(sp.out_s - t0), abs(sp.out_e - t0)))
        return [sp.sid]
    ids: list[str] = []
    for sp in spans:
        if sp.out_e > t0 and sp.out_s < t1 and sp.sid not in ids:
            ids.append(sp.sid)
    return ids


def locate(tl: dict, sid: str) -> tuple[int, int] | None:
    for si, sec in enumerate(tl["sections"]):
        if sid in sec["items"]:
            return si, sec["items"].index(sid)
    return None


def clone(tl: dict) -> dict:
    return copy.deepcopy(tl)
