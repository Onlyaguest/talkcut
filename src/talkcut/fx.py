"""剪映里的「包装」：转场、滤镜、调色、画面特效、推镜头、标题/花字/人名条、字幕样式、配乐、开头结尾淡入淡出。

全部存在时间线的 fx 列表里（跟着版本走，能撤回），生成剪映草稿时由 pyJianYingDraft 写进去。
效果名字只能用剪映自带素材库里的名字（pyJianYingDraft 0.3.1 内置的清单），talkcut fx-list 可以查。

fx 的每一项都挂在句子编号上，不挂在时间上：删句、挪段以后，转场和标题会跟着那句话走。
    {"kind": "transition", "sid": "S0100", "name": "叠化", "dur": 0.5}        S0100 前面加转场
    {"kind": "filter", "ids": "all" | [...], "name": "暖食", "strength": 60}   滤镜
    {"kind": "effect", "ids": ..., "name": "暗角"}                             画面特效
    {"kind": "grade", "ids": ..., "brightness": 0.1, "contrast": 0.05, "saturation": 0.1}   调节（-1～1）
    {"kind": "zoom", "ids": [...], "to": 1.15}                                慢慢推近
    {"kind": "title", "sid": "S0100", "offset": 0, "dur": 3, "text": "…", "style": "标题", "font": .., "intro": .., "outro": .., "huazi": ..}
    {"kind": "bgm", "file": "/abs/a.mp3", "ids": "all", "volume": 0.25, "fade": 2}
    {"kind": "fade", "in": 1.0, "out": 1.5}                                   片头淡入、片尾淡出
    {"kind": "beep", "sid": "S1533", "idx": [0, 1], "src": [12.3, 12.7], "text": "我操"}   这几个字静音、垫一声「哔」
    {"kind": "subtitle_style", "font": .., "size": .., "color": "#FFFFFF", "border": true, "y": -0.8, "huazi": ..}
"""
from __future__ import annotations

from typing import Any

# 类别 → pyJianYingDraft 里的枚举名
CATALOG = {
    "转场": "TransitionType",
    "滤镜": "FilterType",
    "特效": "VideoSceneEffectType",
    "人物特效": "VideoCharacterEffectType",
    "字体": "FontType",
    "文字入场": "TextIntro",
    "文字出场": "TextOutro",
    "文字循环": "TextLoopAnim",
    "画面入场": "IntroType",
    "画面出场": "OutroType",
}

# 文字样式预设（访谈常用三种）：大小、位置、描边、背景
# 手机上看得清（11-24 用户反馈：「可用的字体和字幕要清晰一些」）：字号比原来大一档、粗体、描边加粗、人名条底色更实。
# 默认字体都是剪映字体库里不要会员、发布方允许免费商用的（清单和授权见 docs/上手说明.md「字体」一节）。
CLEAR_FONT = "HarmonyOS_Sans_SC_Bold"     # 字幕、人名条、章节：笔画匀、粗，小字也清楚（HarmonyOS Sans 字体许可，可免费商用）
DISPLAY_FONT = "得意黑"                    # 标题、金句：大字有个性（SIL OFL 1.1 开源）
BORDER_W = 60.0                            # 剪映描边粗细（0–100；原来 40，手机上偏细）
SUB_SIZE = 8.0                             # 字幕默认字号（剪映字号；原来 6）

TEXT_PRESETS: dict[str, dict[str, Any]] = {
    "标题": {"size": 12, "y": 0.0, "x": 0.0, "align": 1, "bold": True, "border": True, "bg": None, "font": DISPLAY_FONT,
             "intro": "渐显", "outro": "渐隐", "dur": 3.0},
    "人名条": {"size": 8, "y": -0.62, "x": -0.55, "align": 0, "bold": True, "border": False, "font": CLEAR_FONT,
              "bg": "#000000", "intro": "向右滑动", "outro": "渐隐", "dur": 4.0},
    "金句": {"size": 10, "y": 0.45, "x": 0.0, "align": 1, "bold": True, "border": True, "bg": None, "font": DISPLAY_FONT,
             "intro": "打字机_I", "outro": "渐隐", "dur": 4.0},
    "章节": {"size": 9, "y": 0.75, "x": -0.6, "align": 0, "bold": True, "border": True, "bg": None, "font": CLEAR_FONT,
             "intro": "羽化向右擦开", "outro": "渐隐", "dur": 3.0},
}



def _enum(cat: str):
    import pyJianYingDraft as d

    if cat not in CATALOG:
        raise ValueError(f"没有「{cat}」这一类。可查：{'、'.join(CATALOG)}")
    return getattr(d, CATALOG[cat])


def lookup(cat: str, name: str):
    """按名字找剪映素材：先全名，再包含；找不到报错并给候选。返回枚举成员。"""
    E = _enum(cat)
    mem = E.__members__
    if name in mem:
        return mem[name]
    hits = [k for k in mem if name in k]
    free = [k for k in hits if not getattr(mem[k].value, "is_vip", False)]
    if len(hits) == 1:
        return mem[hits[0]]
    if free and (len(free) == 1 or name in free[0]):
        return mem[free[0]]
    sug = (free or hits)[:12]
    if sug:
        raise ValueError(f"「{name}」对不上唯一一个{cat}，你说的是：{'、'.join(sug)}？（talkcut fx-list {cat} {name} 看全部）")
    raise ValueError(f"剪映里没有叫「{name}」的{cat}。talkcut fx-list {cat} 看有哪些")


def is_vip(member) -> bool:
    return bool(getattr(member.value, "is_vip", False))


def catalog(cat: str, kw: str = "", limit: int = 80) -> list[tuple[str, bool]]:
    E = _enum(cat)
    rows = [(k, is_vip(m)) for k, m in E.__members__.items() if not kw or kw in k]
    rows.sort(key=lambda r: r[1])          # 免费的排前面
    return rows[:limit]


def check(fx: dict) -> list[str]:
    """改时间线前检查名字都对得上；返回提醒（比如用了会员素材）。"""
    warn = []
    k = fx["kind"]
    pairs = []
    if k == "transition":
        pairs.append(("转场", fx["name"]))
    elif k == "filter":
        pairs.append(("滤镜", fx["name"]))
    elif k == "effect":
        pairs.append(("特效", fx["name"]))
    elif k in ("title", "subtitle_style"):
        for key, cat in (("font", "字体"), ("intro", "文字入场"), ("outro", "文字出场"), ("loop", "文字循环")):
            if fx.get(key):
                pairs.append((cat, fx[key]))
    for cat, name in pairs:
        m = lookup(cat, name)
        if m.name != name:
            warn.append(f"「{name}」按「{m.name}」处理")
        if is_vip(m):
            warn.append(f"{cat}「{m.name}」是剪映会员素材，没会员导出时会被要求开会员或去掉")
    return warn


def ranges(cut, ids) -> list[tuple[float, float]]:
    """一组句子在成片上占的时间段（相邻的合并）。ids='all' 表示全片。"""
    if ids == "all" or ids is None:
        return [(0.0, cut.duration)] if cut.duration > 0 else []
    want = set(ids)
    out: list[list[float]] = []
    for pc in cut.pieces:
        for sp in pc.spans:
            if sp.sid not in want:
                continue
            a, b = sp.out_s, sp.out_e
            if out and a - out[-1][1] < 0.6:
                out[-1][1] = max(out[-1][1], b)
            else:
                out.append([a, b])
    # 盖住整个片段（含两头留白），免得边上露出一小截没效果的
    res = []
    for a, b in out:
        for pc in cut.pieces:
            if pc.out_s <= a < pc.out_e and a - pc.out_s < 0.3:
                a = pc.out_s
            if pc.out_s < b <= pc.out_e and pc.out_e - b < 0.3:
                b = pc.out_e
        res.append((a, b))
    return res


def sentence_start(cut, sid: str) -> float | None:
    for pc in cut.pieces:
        for sp in pc.spans:
            if sp.sid == sid:
                return sp.out_s
    return None


def title_spans(cut, fxl: list[dict]) -> tuple[list[tuple[float, float, dict]], list[str]]:
    """标题 / 人名条 / 金句 / 章节在成片里的 (开始, 结束, fx)。规则和剪映草稿一样：
    同一轨不重叠，后一个顶掉前一个的尾巴；人名条单独一轨。返回 (能放的, 放不了的说明)。"""
    titles, skipped = [], []
    for f in fxl:
        if f["kind"] != "title":
            continue
        t0 = sentence_start(cut, f["sid"])
        if t0 is None:
            skipped.append(describe(f) + "（那句已经删了）")
            continue
        p = TEXT_PRESETS.get(f.get("style", "标题"), TEXT_PRESETS["标题"])
        a = max(0.0, t0 + float(f.get("offset", 0)))
        titles.append([a, min(cut.duration, a + float(f.get("dur") or p["dur"])), f])
    out = []
    for track in ("人名条", "标题"):
        tt = sorted([x for x in titles if (x[2].get("style") == "人名条") == (track == "人名条")], key=lambda x: x[0])
        for i in range(len(tt) - 1):
            tt[i][1] = min(tt[i][1], tt[i + 1][0] - 0.01)
        for a, b, f in tt:
            if b - a < 0.3:
                skipped.append(describe(f) + "（和下一个挨得太近）")
                continue
            out.append((a, b, f))
    return sorted(out, key=lambda x: x[0]), skipped


def describe(fx: dict) -> str:
    k = fx["kind"]
    scope = "全片" if fx.get("ids") in (None, "all") else (
        f"{fx['ids'][0]}–{fx['ids'][-1]}（{len(fx['ids'])} 句）" if isinstance(fx.get("ids"), list) else "")
    if k == "transition":
        return f"转场「{fx['name']}」在 {fx['sid']} 前（{str(fx['dur']) + ' 秒' if fx.get('dur') else '默认时长'}）"
    if k == "filter":
        return f"滤镜「{fx['name']}」强度 {fx.get('strength', 100)}，{scope}"
    if k == "effect":
        return f"画面特效「{fx['name']}」，{scope}"
    if k == "grade":
        parts = [f"{n} {fx[key]:+.2f}" for key, n in (("brightness", "亮度"), ("contrast", "对比度"), ("saturation", "饱和度")) if fx.get(key)]
        return f"调节 {'、'.join(parts)}，{scope}"
    if k == "zoom":
        return f"慢慢推近到 {fx.get('to', 1.15)} 倍，{scope}"
    if k == "title":
        return f"{fx.get('style', '标题')}「{fx['text'].replace(chr(10), '／')}」在 {fx['sid']}（{str(fx['dur']) + ' 秒' if fx.get('dur') else '默认时长'}）"
    if k == "bgm":
        return f"配乐 {fx['file'].replace(chr(92), '/').rsplit('/', 1)[-1]}，音量 {fx.get('volume', 0.25)}，{scope}"
    if k == "fade":
        return f"片头淡入 {fx.get('in', 0)} 秒、片尾淡出 {fx.get('out', 0)} 秒"
    if k == "beep":
        return f"哔声盖住 {fx['sid']} 里的「{fx.get('text', '')}」"
    if k == "subtitle_style":
        return "字幕样式：" + "，".join(f"{a}={fx[a]}" for a in ("font", "size", "color", "border", "y", "huazi") if fx.get(a) is not None)
    return str(fx)


def _hex(c: str) -> tuple[float, float, float]:
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore


def text_segment(text: str, t, *, style: str = "标题", font=None, size=None, color=None, x=None, y=None,
                 intro=None, outro=None, loop=None, huazi=None, border=None, bg=None):
    """按预设做一个文字片段（标题 / 人名条 / 金句 / 章节）。"""
    import pyJianYingDraft as d

    p = dict(TEXT_PRESETS.get(style) or TEXT_PRESETS["标题"])
    kw: dict[str, Any] = {}
    if font or p.get("font"):
        kw["font"] = lookup("字体", font or p["font"])
    seg = d.TextSegment(
        text, t,
        style=d.TextStyle(size=float(size or p["size"]), bold=p["bold"], align=p["align"],
                          color=_hex(color) if color else (1.0, 1.0, 1.0), auto_wrapping=True),
        clip_settings=d.ClipSettings(transform_x=float(p["x"] if x is None else x), transform_y=float(p["y"] if y is None else y)),
        border=d.TextBorder(width=BORDER_W) if (p["border"] if border is None else border) else None,
        background=d.TextBackground(color=bg or p["bg"], alpha=0.8, round_radius=0.2) if (bg or p["bg"]) else None,
        **kw,
    )
    dur_us = t.duration
    for key, cat in (("intro", "文字入场"), ("outro", "文字出场")):
        name = {"intro": intro, "outro": outro}[key] or p.get(key)
        if name and name != "无":
            seg.add_animation(lookup(cat, name), duration=min(500_000, dur_us // 3))
    if loop:
        seg.add_animation(lookup("文字循环", loop))
    if huazi:
        seg.add_effect(str(huazi))
    return seg


BEEP_PAD = 0.04   # 哔声两头各多盖 40 毫秒，防止字头字尾漏出来


def beep_spans(cut, fxl: list[dict]) -> list[tuple[float, float]]:
    """哔声在成片里的时间段：按 fx 里记的原素材时间，映射到还留在时间线上的片段（删掉的字自然没有）。"""
    out: list[tuple[float, float]] = []
    for f in fxl:
        if f["kind"] != "beep":
            continue
        a, b = float(f["src"][0]) - BEEP_PAD, float(f["src"][1]) + BEEP_PAD
        for pc in cut.pieces:
            lo, hi = max(a, pc.src_s), min(b, pc.src_s + (pc.out_e - pc.out_s))
            if hi > lo:
                out.append((pc.out_s + (lo - pc.src_s), pc.out_s + (hi - pc.src_s)))
    out.sort()
    merged: list[list[float]] = []
    for a, b in out:
        if merged and a <= merged[-1][1] + 1e-3:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


def beep_wav(proj) -> "Path":
    """1kHz 正弦波 3 秒（48k 双声道），给剪映 / 达芬奇当哔声素材，只生成一次。"""
    from pathlib import Path

    from . import media

    dst = Path(proj.proxy_dir) / "哔声_1kHz.wav"
    if not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        media.run(["-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=3", "-af", "volume=0.35",
                   "-ac", "2", "-c:a", "pcm_s16le", str(dst)])
    return dst
