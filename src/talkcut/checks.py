"""机械检查：口吃、重说、主持人占比、段开头虚词。

只读时间线、不改它：`talkcut stutter` 用 find_stutters 的结果去删字，`talkcut status` 用这里的报告打 ⚠。
规则都是固定的词表和算术，不靠模型；拿不准的（重说）只列出来，交给模型或人判断。
"""
from __future__ import annotations

import re

from .timeline import Cut, Index, settings_of

# 口吃：这些虚词、代词连说两遍以上，删前面多说的，留最后一遍。
# 叠词（爸爸、妈妈、默默、看看、常常）不在表里，不会误删；会撞正常词的字也不放：的（的的确确）、一（一一对应）、对（对对对是附和）。
STUTTER_UNITS = {
    "我", "你", "他", "她", "它", "这", "那", "就", "是", "有", "在", "也", "都", "会", "要", "能", "去", "把", "跟", "么",
    "我们", "他们", "你们", "这个", "那个", "这么", "那么", "就是", "然后", "其实", "所以", "因为", "但是", "如果", "可能",
}

# 段开头的虚词：一段从这些词起头，观众会觉得前面少了一截（思路参考 joeseesun/subcast 的开头检查，词表和代码自己写的）。
LEAD_WORDS = ("然后", "所以", "但是", "而且", "因为", "那么", "那个", "就是", "以及", "嗯", "呃", "但")


def _bare(tok) -> str:
    return re.sub(r"[^\w]", "", str(tok)).lower()


def _kept(tl: dict, sid: str, idx: Index) -> list[int]:
    cut = set((tl.get("word_cuts") or {}).get(sid, []))
    return [k for k in range(len(idx.by_id[sid]["tokens"])) if k not in cut]


def kept_text(tl: dict, sid: str, idx: Index) -> str:
    toks = idx.by_id[sid]["tokens"]
    return "".join(str(toks[k][0]) for k in _kept(tl, sid, idx))


def _order(tl: dict) -> list[tuple[int, str]]:
    return [(si, sid) for si, sec in enumerate(tl["sections"]) for sid in sec["items"]]


def find_stutters(tl: dict, idx: Index) -> list[dict]:
    """成片里还留着的口吃：[{sid, idx: [要删的字序号], unit: '因为', word: '因为因为', after: 删完这句的样子}]，一处一条。"""
    out: list[dict] = []
    kept_on_purpose = set(tl.get("stutter_kept") or [])   # 复核没过、保持原样的，不再报
    for _, sid in _order(tl):
        toks = idx.by_id[sid]["tokens"]
        ks = _kept(tl, sid, idx)
        bare = [_bare(toks[k][0]) for k in ks]
        if len({b for b in bare if b}) <= 1:
            continue                      # 整句只有「是是是」「我我」这种，不动（附和，或者删了就没了）
        hits: list[tuple[list[int], str]] = []
        i = 0
        while i < len(ks):
            for n in (2, 1):
                unit = "".join(bare[i:i + n])
                if len(bare[i:i + n]) < n or unit not in STUTTER_UNITS:
                    continue
                j = i
                while len(bare[j + n:j + 2 * n]) == n and "".join(bare[j + n:j + 2 * n]) == unit:
                    j += n
                if j > i:
                    hits.append((ks[i:j], unit))
                    i = j                 # 留最后一遍，从它接着往后看
                    break
            else:
                i += 1
        drop_all = {k for d, _ in hits for k in d}
        after = "".join(str(toks[k][0]) for k in ks if k not in drop_all)
        for d, u in hits:
            if words_ref(sid, d) in kept_on_purpose:
                continue
            out.append({"sid": sid, "idx": d, "unit": u, "word": "".join(_bare(toks[k][0]) for k in d) + u, "after": after})
    return out


def find_restarts(tl: dict, idx: Index) -> list[dict]:
    """重说：同一段里、原素材紧挨着的同一个人，下一句把上一句的开头又说了一遍。只列出来，不删。"""
    out = []
    od = _order(tl)
    for (sa, a), (sb, b) in zip(od, od[1:]):
        if sa != sb or idx.by_id[a]["spk"] != idx.by_id[b]["spk"] or idx.order[b] != idx.order[a] + 1:
            continue
        p, q = _bare(kept_text(tl, a, idx)), _bare(kept_text(tl, b, idx))
        if len(p) >= 3 and q.startswith(p[:min(len(p), 5)]):
            out.append({"first": a, "second": b, "first_text": kept_text(tl, a, idx), "second_text": kept_text(tl, b, idx)})
    return out


def host_ids(cfg: dict) -> list[str]:
    """主持人：talkcut speaker S1 --host 标过的；一个都没标，就看头衔里有没有「主持」。"""
    sp = cfg.get("speakers", {})
    marked = [k for k, v in sp.items() if v.get("host") is True]
    if marked:
        return marked
    return [k for k, v in sp.items() if v.get("host") is not False and "主持" in str(v.get("role") or "")]


def host_shares(cut: Cut, tl: dict, cfg: dict) -> dict:
    """按段算主持人说话时长占比（保留下来的字，从第一个字到最后一个字）。"""
    hosts = set(host_ids(cfg))
    per: dict[int, dict[str, float]] = {}
    for pc in cut.pieces:
        for sp in pc.spans:
            d = per.setdefault(sp.sec, {})
            d[sp.spk] = d.get(sp.spk, 0.0) + max(0.0, sp.e - sp.s)
    st = settings_of(tl)
    floor = float(st.get("host_min") or 0)
    rows = []
    for si, sec in enumerate(tl["sections"]):
        d = per.get(si, {})
        tot = sum(d.values())
        h = sum(v for k, v in d.items() if k in hosts)
        s, e = cut.section_ranges[si]
        short = (e - s) < 30
        share = h / tot if tot else 0.0
        rows.append({"sec": si, "name": sec["name"], "share": share, "seconds": e - s, "short": short,
                     "low": bool(hosts) and floor > 0 and not short and tot > 0 and share < floor})
    tot = sum(v for d in per.values() for v in d.values())
    h = sum(v for d in per.values() for k, v in d.items() if k in hosts)
    return {"hosts": sorted(hosts), "floor": floor, "overall": h / tot if tot else 0.0, "sections": rows}


def lead_word_issues(tl: dict, idx: Index) -> list[dict]:
    """每段第一句（按删字后的实际文字）以虚词起头的：[{sec, name, sid, word, idx: 要删的字序号, text}]。"""
    out = []
    for si, sec in enumerate(tl["sections"]):
        if not sec["items"]:
            continue
        sid = sec["items"][0]
        toks = idx.by_id[sid]["tokens"]
        ks = _kept(tl, sid, idx)
        bare = [_bare(toks[k][0]) for k in ks]
        joined = "".join(bare)
        for w in LEAD_WORDS:
            if joined.startswith(w) and len(joined) > len(w):
                n, got = 0, ""
                while n < len(bare) and len(got) < len(w):
                    got += bare[n]
                    n += 1
                if got != w:
                    break                 # 虚词和下一个字粘在一个时间戳单位里（英文混排），删不干净就不提示
                out.append({"sec": si, "name": sec["name"], "sid": sid, "word": w, "idx": ks[:n],
                            "text": kept_text(tl, sid, idx)})
                break
    return out


def words_ref(sid: str, ids: list[int]) -> str:
    """字序号 → 命令里的写法：S0412:3 或 S0412:3-4（连续的）；不连续的拆成几个。"""
    parts, run = [], [ids[0]]
    for k in ids[1:]:
        if k == run[-1] + 1:
            run.append(k)
        else:
            parts.append(run)
            run = [k]
    parts.append(run)
    return " ".join(f"{sid}:{r[0]}" if len(r) == 1 else f"{sid}:{r[0]}-{r[-1]}" for r in parts)
