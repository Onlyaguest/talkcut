"""剪辑操作。每个操作：拿当前时间线的副本 → 改 → 返回一句人话说明。

一次 talkcut 命令（或一次 talkcut apply 里的一串操作）= 一个版本 = 撤回一步。
AI 只能通过这些操作改时间线，不许直接改 JSON。
"""
from __future__ import annotations

import re
from typing import Callable

from .timeline import (Cut, Index, build, clone, empty_timeline, is_section_ref, locate, resolve, section_index,
                       settings_of)
from .project import DEFAULT_SETTINGS

FILLERS_SAFE = {"嗯", "呃", "额", "唔", "呣", "嗯嗯", "呃呃"}


def _short(text: str, n: int = 24) -> str:
    return text if len(text) <= n else text[:n] + "…"


def _dur(sids: list[str], idx: Index) -> float:
    return sum(idx.by_id[s]["end"] - idx.by_id[s]["start"] for s in sids)


def _expand(refs: list[str], tl: dict, idx: Index, cut: Cut | None) -> list[dict]:
    return [resolve(r, tl, idx, cut) for r in refs]


def _in_timeline(tl: dict) -> set[str]:
    return {sid for sec in tl["sections"] for sid in sec["items"]}


# ---------------- 粗剪 ----------------

def op_keep_all(tl: dict, idx: Index, cut, *, name: str = "全片") -> str:
    tl["sections"] = [{"name": name, "items": [s["id"] for s in idx.list]}]
    return f"整条素材放进时间线（{len(idx.list)} 句），作为一段「{name}」"


def op_rough(tl: dict, idx: Index, cut, *, sections: list[dict]) -> str:
    """方案：[{"name": "开场", "ranges": ["S0001-S0012", "S0030"]}, …]，顺序就是成片顺序。"""
    new = []
    seen: set[str] = set()
    for sec in sections:
        items: list[str] = []
        for r in sec["ranges"]:
            got = resolve(r, empty_timeline(), idx, None)
            if got["kind"] != "sentences":
                raise ValueError(f"粗剪方案里只能写句子范围，不能写：{r}")
            for sid in got["ids"]:
                if sid in seen:
                    raise ValueError(f"{sid} 在方案里出现了两次")
                seen.add(sid)
                items.append(sid)
        if items:
            new.append({"name": sec["name"], "items": items})
    tl["sections"] = new
    kept = len(seen)
    return f"按方案粗剪：{len(new)} 段，留 {kept} 句 / 原 {len(idx.list)} 句"


# ---------------- 删 / 加回 ----------------

def op_delete(tl: dict, idx: Index, cut, *, refs: list[str]) -> str:
    msgs = []
    sec_to_drop: list[int] = []
    for r in _expand(refs, tl, idx, cut):
        if r["kind"] == "section":
            sec_to_drop.append(r["index"])
        elif r["kind"] == "words":
            wc = tl.setdefault("word_cuts", {}).setdefault(r["sid"], [])
            for i in r["idx"]:
                if i not in wc:
                    wc.append(i)
            wc.sort()
            toks = idx.by_id[r["sid"]]["tokens"]
            msgs.append(f"删掉 {r['sid']} 里的「{''.join(toks[i][0] for i in r['idx'])}」")
            if len(wc) >= len(toks):
                loc = locate(tl, r["sid"])
                if loc:
                    tl["sections"][loc[0]]["items"].remove(r["sid"])
        else:
            gone = []
            for sid in r["ids"]:
                loc = locate(tl, sid)
                if loc:
                    tl["sections"][loc[0]]["items"].remove(sid)
                    gone.append(sid)
            if not gone:
                msgs.append(f"{r['ids'][0]}… 本来就不在成片里")
                continue
            first = idx.by_id[gone[0]]["text"]
            rng = gone[0] if len(gone) == 1 else f"{gone[0]}–{gone[-1]}（{len(gone)} 句）"
            msgs.append(f"删掉 {rng}：「{_short(first)}」约 {_dur(gone, idx):.0f} 秒")
    for i in sorted(set(sec_to_drop), reverse=True):
        sec = tl["sections"].pop(i)
        msgs.append(f"删掉整段「{sec['name']}」（{len(sec['items'])} 句，约 {_dur(sec['items'], idx):.0f} 秒）")
    tl["sections"] = [s for s in tl["sections"] if s["items"]]
    return "；".join(msgs)


def op_restore(tl: dict, idx: Index, cut, *, refs: list[str]) -> str:
    """把删掉的句子（或句内删掉的字）加回来，放回原素材顺序里最近的位置。"""
    msgs = []
    for r in _expand(refs, tl, idx, cut):
        if r["kind"] == "words":
            wc = tl.get("word_cuts", {}).get(r["sid"], [])
            tl["word_cuts"][r["sid"]] = [i for i in wc if i not in r["idx"]]
            if not tl["word_cuts"][r["sid"]]:
                del tl["word_cuts"][r["sid"]]
            if not locate(tl, r["sid"]):
                r = {"kind": "sentences", "ids": [r["sid"]]}
            else:
                msgs.append(f"{r['sid']} 删掉的字加回来了")
                continue
        if r["kind"] == "section":
            raise ValueError("段落还在时间线上，不用加回。要找回删掉的整段，请用句子范围或 talkcut undo")
        added = []
        for sid in r["ids"]:
            if locate(tl, sid):
                continue
            o = idx.order[sid]
            # 找原素材里在它前面、而且还在成片里的最近一句，插到它后面
            placed = False
            for k in range(o - 1, -1, -1):
                loc = locate(tl, idx.list[k]["id"])
                if loc:
                    tl["sections"][loc[0]]["items"].insert(loc[1] + 1, sid)
                    placed = True
                    break
            if not placed:
                for k in range(o + 1, len(idx.list)):
                    loc = locate(tl, idx.list[k]["id"])
                    if loc:
                        tl["sections"][loc[0]]["items"].insert(loc[1], sid)
                        placed = True
                        break
            if not placed:
                tl["sections"].append({"name": "加回的片段", "items": [sid]})
            added.append(sid)
            if sid in tl.get("word_cuts", {}) and len(tl["word_cuts"][sid]) >= len(idx.by_id[sid]["tokens"]):
                del tl["word_cuts"][sid]
        if added:
            msgs.append(f"加回 {added[0]}{'–' + added[-1] if len(added) > 1 else ''}：「{_short(idx.by_id[added[0]]['text'])}」")
    return "；".join(msgs) or "没有需要加回的"


# ---------------- 挪位置 / 段落 ----------------

def _take_sentences(tl: dict, ids: list[str]) -> list[str]:
    taken = []
    for sid in ids:
        loc = locate(tl, sid)
        if loc:
            tl["sections"][loc[0]]["items"].remove(sid)
            taken.append(sid)
    return taken


def op_move(tl: dict, idx: Index, cut, *, ref: str, before: str | None = None, after: str | None = None,
            to: str | None = None, name: str | None = None) -> str:
    """挪段落或一串句子。
    - 挪整段：ref=段2，目标 before/after 另一段，或 to=start/end
    - 挪句子：目标是句子 → 插进那句所在的段；目标是段/开头/结尾 → 自成一段（name 是段名）
    """
    if sum(x is not None for x in (before, after, to)) != 1:
        raise ValueError("move 要且只要一个目标：--before / --after / --to start|end")
    secs = tl["sections"]
    if is_section_ref(ref):
        i = section_index(tl, ref)
        sec = secs.pop(i)
        if to:
            pos = 0 if to == "start" else len(secs)
        else:
            tgt = before or after
            if not is_section_ref(tgt):
                loc = locate({"sections": secs}, resolve(tgt, tl, idx, cut)["ids"][0])
                if not loc:
                    raise ValueError(f"{tgt} 不在成片里")
                j = loc[0]
            else:
                j = section_index({"sections": secs}, tgt) if not re.fullmatch(r"(?:段|P|p)\d+", tgt) else \
                    int(re.findall(r"\d+", tgt)[0]) - 1 - (1 if int(re.findall(r"\d+", tgt)[0]) - 1 > i else 0)
            pos = j if before else j + 1
        secs.insert(pos, sec)
        if name:
            sec["name"] = name
        return f"把段「{sec['name']}」挪到第 {pos + 1} 段的位置"

    r = resolve(ref, tl, idx, cut)
    if r["kind"] != "sentences":
        raise ValueError("move 只能挪整段或整句")
    tgt = before or after
    tgt_sid = None
    if tgt and not is_section_ref(tgt):
        tgt_sid = resolve(tgt, tl, idx, cut)["ids"][0]
        if tgt_sid in r["ids"]:
            raise ValueError("目标位置在要挪的句子里面")
    tgt_sec = section_index(tl, tgt) if tgt and is_section_ref(tgt) else None
    tgt_sec_obj = secs[tgt_sec] if tgt_sec is not None else None
    moved = _take_sentences(tl, r["ids"])
    if not moved:
        raise ValueError("这些句子不在成片里，先 restore 加回来")
    if tgt_sid:
        loc = locate(tl, tgt_sid)
        if not loc:
            raise ValueError(f"{tgt_sid} 不在成片里")
        si, k = loc
        k = k if before else k + 1
        tl["sections"][si]["items"][k:k] = moved
        where = f"{'放到' if before else '接在'} {tgt_sid} {'前面' if before else '后面'}"
    else:
        newsec = {"name": name or f"挪过来的：{_short(idx.by_id[moved[0]]['text'], 10)}", "items": moved}
        live = [s for s in tl["sections"] if s["items"]]
        if to:
            pos = 0 if to == "start" else len(live)
        else:
            pos = next(i for i, s in enumerate(live) if s is tgt_sec_obj) if tgt_sec_obj in live else len(live)
            pos = pos if before else pos + 1
        live.insert(pos, newsec)
        tl["sections"] = live
        where = f"自成一段「{newsec['name']}」放在第 {pos + 1} 段"
    tl["sections"] = [s for s in tl["sections"] if s["items"]]
    return f"把 {moved[0]}–{moved[-1]}（{len(moved)} 句，「{_short(idx.by_id[moved[0]]['text'])}」）{where}"


def op_split(tl: dict, idx: Index, cut, *, at: str, name: str) -> str:
    sid = resolve(at, tl, idx, cut)["ids"][0]
    loc = locate(tl, sid)
    if not loc:
        raise ValueError(f"{sid} 不在成片里")
    si, k = loc
    sec = tl["sections"][si]
    if k == 0:
        sec["name"] = name
        return f"{sid} 本来就是段首，把这段改名为「{name}」"
    tl["sections"].insert(si + 1, {"name": name, "items": sec["items"][k:]})
    sec["items"] = sec["items"][:k]
    return f"从 {sid} 起分出新段「{name}」"


def op_rename(tl: dict, idx: Index, cut, *, section: str, name: str) -> str:
    i = section_index(tl, section)
    old = tl["sections"][i]["name"]
    tl["sections"][i]["name"] = name
    return f"段 {i + 1}「{old}」改名为「{name}」"


def op_merge(tl: dict, idx: Index, cut, *, section: str) -> str:
    """把这一段并进它前一段。"""
    i = section_index(tl, section)
    if i == 0:
        raise ValueError("第一段前面没有段可并")
    sec = tl["sections"].pop(i)
    tl["sections"][i - 1]["items"] += sec["items"]
    return f"段「{sec['name']}」并进前一段「{tl['sections'][i - 1]['name']}」"


# ---------------- 机位 ----------------

def op_camera(tl: dict, idx: Index, cut, *, refs: list[str], camera: str, cameras: list[str]) -> str:
    if camera != "auto" and camera not in cameras:
        raise ValueError(f"没有机位「{camera}」。现有机位：{', '.join(cameras)}")
    ov = tl.setdefault("cam_override", {})
    n = 0
    for r in _expand(refs, tl, idx, cut):
        ids = tl["sections"][r["index"]]["items"] if r["kind"] == "section" else \
            ([r["sid"]] if r["kind"] == "words" else r["ids"])
        for sid in ids:
            if camera == "auto":
                ov.pop(sid, None)
            else:
                ov[sid] = camera
            n += 1
    return f"{n} 句{'恢复自动切机位' if camera == 'auto' else '固定用机位 ' + camera}"


# ---------------- 去口癖 / 参数 ----------------

def op_fillers(tl: dict, idx: Index, cut, *, words: list[str] | None = None) -> str:
    """删掉成片里单独出现的语气词（默认只删 嗯/呃/额/唔 这类，没有歧义的）。"""
    fill = set(words) if words else FILLERS_SAFE
    keep = _in_timeline(tl)
    wc = tl.setdefault("word_cuts", {})
    n, whole = 0, []
    for sid in keep:
        toks = idx.by_id[sid]["tokens"]
        bare = [re.sub(r"[^\w]", "", t[0]) for t in toks]
        hit = [i for i, b in enumerate(bare) if b in fill]
        if not hit:
            continue
        cur = set(wc.get(sid, []))
        new = set(hit) - cur
        if not new:
            continue
        cur |= new
        n += len(new)
        if len(cur) >= len(toks):
            whole.append(sid)
            wc.pop(sid, None)
        else:
            wc[sid] = sorted(cur)
    if whole:
        for sid in whole:
            loc = locate(tl, sid)
            if loc:
                tl["sections"][loc[0]]["items"].remove(sid)
        tl["sections"] = [s for s in tl["sections"] if s["items"]]
    return f"去掉 {n} 个语气词（{'/'.join(sorted(fill))}），其中 {len(whole)} 句整句只有语气词，整句删了"


def op_stutter(tl: dict, idx: Index, cut, *, skip: list[str] | None = None) -> str:
    """去口吃：虚词、代词连说两遍以上（我我、因为因为、就是就是），删前面多说的，留最后一遍。叠词不动；重说只列不删。
    skip：复核没过、保持原样的那几处（写法 S1351:0、S0412:2-3，和 talkcut stutter 列出来的一样）。"""
    from .checks import find_restarts, find_stutters, words_ref

    skip_set = set(skip or [])
    all_hits = find_stutters(tl, idx)
    hits = [h for h in all_hits if words_ref(h["sid"], h["idx"]) not in skip_set]
    if skip_set:
        tl["stutter_kept"] = sorted(set(tl.get("stutter_kept") or []) | skip_set)
    wc = tl.setdefault("word_cuts", {})
    for h in hits:
        wc[h["sid"]] = sorted(set(wc.get(h["sid"], [])) | set(h["idx"]))
    if not wc:
        tl.pop("word_cuts", None)
    n_sent = len({h["sid"] for h in hits})
    eg = "、".join(f"{h['sid']}「{h['word']}」" for h in hits[:4])
    rs = find_restarts(tl, idx)
    return (f"去口吃 {len(hits)} 处（{n_sent} 句）" + (f"：{eg}{'…' if len(hits) > 4 else ''}" if hits else "") +
            (f"；{len(all_hits) - len(hits)} 处复核没过、保持原样" if len(all_hits) > len(hits) else "") +
            (f"；另有 {len(rs)} 处重说没动（talkcut stutter --dry 看）" if rs else ""))


def op_set(tl: dict, idx: Index, cut, *, values: dict) -> str:
    st = tl.setdefault("settings", {})
    msgs = []
    for k, v in values.items():
        if k not in DEFAULT_SETTINGS:
            raise ValueError(f"没有这个参数：{k}。可以设：{', '.join(DEFAULT_SETTINGS)}")
        old = settings_of(tl).get(k)
        st[k] = v
        msgs.append(f"{k}: {old} → {v}")
    return "改参数 " + "，".join(msgs)


# ---------------- 剪映包装（转场、滤镜、标题、配乐…） ----------------

def _ids_of(refs, tl: dict, idx: Index, cut) -> list[str] | str:
    """范围写法 → 句子编号列表；不写或写「全片」= 'all'。"""
    if not refs or refs in ("all", ["all"], ["全片"], "全片"):
        return "all"
    ids: list[str] = []
    for r in _expand(refs if isinstance(refs, list) else [refs], tl, idx, cut):
        got = tl["sections"][r["index"]]["items"] if r["kind"] == "section" else ([r["sid"]] if r["kind"] == "words" else r["ids"])
        ids += [x for x in got if x not in ids]
    keep = _in_timeline(tl)
    ids = [x for x in ids if x in keep]
    if not ids:
        raise ValueError("这个范围里的句子都不在成片里")
    return ids


def _first_sid(ref: str, tl: dict, idx: Index, cut) -> str:
    r = resolve(ref, tl, idx, cut)
    sid = tl["sections"][r["index"]]["items"][0] if r["kind"] == "section" else (r["sid"] if r["kind"] == "words" else r["ids"][0])
    if not locate(tl, sid):
        raise ValueError(f"{sid} 不在成片里")
    return sid


def op_fx(tl: dict, idx: Index, cut, *, kind: str, refs=None, at: str | None = None, **kw) -> str:
    from . import fx as FX

    lst = tl.setdefault("fx", [])
    item: dict = {"kind": kind}
    item.update({k: v for k, v in kw.items() if v is not None})
    if kind == "transition":
        if at in ("段间", "每段之间", "between-sections"):
            sids = [sec["items"][0] for sec in tl["sections"][1:] if sec["items"]]
            if not sids:
                raise ValueError("只有一段，没有段与段之间")
        else:
            sids = [_first_sid(at or "", tl, idx, cut)]
        warn = FX.check(item | {"sid": sids[0]})
        n = 0
        for sid in sids:
            lst[:] = [f for f in lst if not (f["kind"] == "transition" and f["sid"] == sid)]   # 一处只能有一个转场
            lst.append(dict(item, sid=sid))
            n += 1
        msg = f"加转场「{FX.lookup('转场', item['name']).name}」{n} 处" + (f"（{sids[0]} 前）" if n == 1 else "（每段之间）")
        return msg + ("；" + "；".join(warn) if warn else "")
    if kind in ("title",):
        if not at:
            raise ValueError("标题要说放在哪句：--at S0100 或 @00:05")
        item["sid"] = _first_sid(at, tl, idx, cut)
    elif kind in ("filter", "effect", "grade", "zoom", "bgm"):
        item["ids"] = _ids_of(refs, tl, idx, cut)
        if kind == "zoom" and item["ids"] == "all":
            raise ValueError("推镜头要指定范围（一句或几句），全片推不合适")
    elif kind == "beep":
        if not refs:
            raise ValueError("哔声要说盖哪几个字：talkcut beep S1533:0-1（字序号用 talkcut show S1533 --tokens 看）")
        msgs = []
        for ref in (refs if isinstance(refs, list) else [refs]):
            r = resolve(ref, tl, idx, cut)
            if r["kind"] != "words":
                raise ValueError(f"哔声只盖几个字，要写成 S1533:0-1 这种：{ref}")
            toks = idx.by_id[r["sid"]]["tokens"]
            a, b = r["idx"][0], r["idx"][-1]
            it = {"kind": "beep", "sid": r["sid"], "idx": [a, b], "src": [float(toks[a][1]), float(toks[b][2])],
                  "text": "".join(str(toks[i][0]) for i in range(a, b + 1))}
            lst[:] = [f for f in lst if not (f["kind"] == "beep" and f["sid"] == it["sid"] and f["idx"] == it["idx"])]
            lst.append(it)
            msgs.append(FX.describe(it))
        return "加" + "；".join(msgs) + "（对白这几个字静音，同一位置垫 1kHz 哔声；字幕要打星号用 fix-text）"
    elif kind in ("fade", "subtitle_style"):
        lst[:] = [f for f in lst if f["kind"] != kind]          # 全片只有一个，新的替换旧的
    else:
        raise ValueError(f"不认识的包装：{kind}")
    if kind == "bgm":
        from pathlib import Path
        p = Path(item["file"]).expanduser().resolve()
        if not p.exists():
            raise ValueError(f"找不到配乐文件：{p}")
        item["file"] = str(p)
    warn = FX.check(item)
    lst.append(item)
    return "加" + FX.describe(item) + ("；" + "；".join(warn) if warn else "")


def op_fx_remove(tl: dict, idx: Index, cut, *, which) -> str:
    from . import fx as FX

    lst = tl.setdefault("fx", [])
    if not lst:
        raise ValueError("现在没有任何包装效果")
    names = {"转场": "transition", "滤镜": "filter", "特效": "effect", "调节": "grade", "调色": "grade", "推镜头": "zoom",
             "标题": "title", "花字": "title", "配乐": "bgm", "音乐": "bgm", "淡入淡出": "fade", "字幕样式": "subtitle_style",
             "哔声": "beep", "哔": "beep"}
    gone = []
    for w in (which if isinstance(which, list) else [which]):
        w = str(w)
        if w.isdigit():
            i = int(w) - 1
            if not 0 <= i < len(lst):
                raise ValueError(f"没有第 {w} 个效果（现在 {len(lst)} 个，talkcut fx 看编号）")
            gone.append(lst[i])
        elif w in ("全部", "all"):
            gone += lst
        else:
            k = names.get(w, w)
            hit = [f for f in lst if f["kind"] == k]
            if not hit:
                raise ValueError(f"没有「{w}」类的效果")
            gone += hit
    tl["fx"] = [f for f in lst if all(f is not g for g in gone)]
    return "去掉 " + "；".join(FX.describe(g) for g in gone)


def op_namecards(tl: dict, idx: Index, cut, *, cfg_speakers: dict, dur: float = 4.0) -> str:
    """每个说话人第一次开口时加人名条（名字 + 头衔，头衔用 talkcut speaker --role 设）。"""
    lst = tl.setdefault("fx", [])
    lst[:] = [f for f in lst if not (f["kind"] == "title" and f.get("auto") == "namecard")]
    seen, n = set(), 0
    order = [sid for sec in tl["sections"] for sid in sec["items"]]
    for sid in order:
        spk = idx.by_id[sid]["spk"]
        if spk in seen:
            continue
        seen.add(spk)
        info = cfg_speakers.get(spk) or {}
        name = info.get("name") or spk
        if name == spk:
            continue     # 还没认人的不加
        text = name + (f"\n{info['role']}" if info.get("role") else "")
        lst.append({"kind": "title", "style": "人名条", "sid": sid, "text": text, "dur": dur, "auto": "namecard"})
        n += 1
    if not n:
        raise ValueError("说话人还没起名字，先 talkcut speaker S0 --name 名字 --role 头衔")
    return f"给 {n} 位说话人加人名条（第一次开口时出现 {dur} 秒）"



def op_fix_text(tl: dict, idx: Index, cut, *, pairs: dict) -> str:
    fx = tl.setdefault("text_fix", {})
    msgs = []
    for a, b in pairs.items():
        if b == "":
            if fx.pop(a, None) is not None:
                msgs.append(f"取消「{a}」的替换")
            continue
        n = sum(s["text"].count(a) for s in idx.list)
        fx[a] = b
        msgs.append(f"字幕里「{a}」→「{b}」（全文 {n} 处）")
    return "；".join(msgs) or "没有变化"


def op_unlock(tl: dict, idx: Index, cut, *, which: list[str]) -> str:
    """放开人改过的地方（talkcut import 记的锁）。只有人明说「这处可以动了」才用。"""
    locks = tl.get("locks") or []
    if not locks:
        raise ValueError("没有锁着的人改")
    if [w for w in which if w in ("全部", "all")]:
        ids = {l["id"] for l in locks}
    else:
        try:
            ids = {int(w) for w in which}
        except ValueError:
            raise ValueError(f"写锁号（talkcut locks 能看），或者「全部」：{' '.join(which)}")
        miss = ids - {l["id"] for l in locks}
        if miss:
            raise ValueError(f"没有第 {'、'.join(map(str, sorted(miss)))} 号锁（现在有：{'、'.join(str(l['id']) for l in locks)}）")
    tl["locks"] = [l for l in locks if l["id"] not in ids]
    return f"放开第 {'、'.join(map(str, sorted(ids)))} 处人改（之后 AI 可以改这些地方）"


OPS: dict[str, Callable] = {
    "keep-all": op_keep_all, "rough": op_rough, "delete": op_delete, "restore": op_restore,
    "move": op_move, "split": op_split, "rename": op_rename, "merge": op_merge,
    "camera": op_camera, "fillers": op_fillers, "stutter": op_stutter, "set": op_set,
    "fx": op_fx, "fx-remove": op_fx_remove, "namecards": op_namecards, "fix-text": op_fix_text,
    "unlock": op_unlock,
}


def apply_ops(tl: dict, idx: Index, cfg: dict, ops: list[dict]) -> tuple[dict, list[str]]:
    """按顺序执行一串操作（全部成功才算数）。每步之后重算时间线，后面的 @时间 指代按改过的算。"""
    tl = clone(tl)
    msgs = []
    for op in ops:
        op = dict(op)
        name = op.pop("op")
        fn = OPS.get(name)
        if fn is None:
            raise ValueError(f"没有这个操作：{name}。可用：{', '.join(OPS)}")
        if name == "camera":
            op["cameras"] = list(cfg.get("cameras", {}))
        if name == "namecards":
            op["cfg_speakers"] = cfg.get("speakers", {})
        cut = build(tl, idx, cfg) if tl["sections"] else None
        msgs.append(fn(tl, idx, cut, **op))
    # 人在达芬奇 / PR 里改过的地方（talkcut import 记的锁）：这次修改要是盖掉了，整次不算
    from .nle import check_locks
    bad = check_locks(tl, idx)
    if bad:
        more = f"（还有 {len(bad) - 5} 处）" if len(bad) > 5 else ""
        raise ValueError("这次修改会盖掉人在剪辑软件里改过的地方，没改：\n  " + "\n  ".join(bad[:5]) + more +
                         "\n  换个改法绕开这些地方；人明说可以动了，再 talkcut unlock 锁号")
    return tl, msgs
