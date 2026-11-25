"""模拟「人在 PR / 达芬奇 / Final Cut 里改片子再导出」——给 talkcut import 做实测用。

故意不用 talkcut 的任何代码，也不用 OpenTimelineIO：只用 ElementTree 读交付包里的「时间线.xml」对白轨，
在一张「片段表」（成片顺序 × 原素材入出点）上做剪辑软件里的那几种操作（波纹删除、挪一段、拖入点、拖出点、加标记），
再按真软件导出的样子写回：
    PR 风格 FCP7 XML（xmeml v4：clipitem 带 start/end/in/out、masterclipid、link，标记在 sequence 下，有名称和注释两栏）
    Final Cut 风格 FCPXML 1.10（asset-clip、标记挂在片段上）
    CMX3600 EDL（达芬奇 / PR 都能导出）

用法：python tests/sim_nle_edit.py 交付包/时间线.xml 改法.json 输出目录 [--sentences 剪辑工程/sentences.json]
改法.json（时间都是「原素材」秒，像剪辑师看着波形在停顿里下刀）：
  [{"do": "delete", "src": [a, b]},                 波纹删除原素材 a–b 这一截
   {"do": "move", "src": [a, b], "to_src": t},       把原素材 a–b 那截挪到「原素材 t 那一刻」所在片段的前面；t 写 "start" = 片头
   {"do": "trim_in", "at_src": t, "new_in": x},      入点在原素材 t 的那个片段，入点拖到 x
   {"do": "trim_out", "at_src": t, "new_out": x},    出点在原素材 t 的那个片段，出点拖到 x
   {"do": "marker", "at_src": t, "name": "...", "comment": "..."}]
写 --snap 时 a / b / x 会吸到 sentences.json 里最近两个字之间的停顿正中（剪辑师在停顿里下刀）。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path


def read_dialogue(xml_path: Path):
    root = ET.parse(xml_path).getroot()
    seq = root.find(".//sequence")
    fps = int(seq.find("rate/timebase").text)
    name = seq.find("name").text
    files = {}
    for f in root.iter("file"):
        if f.find("pathurl") is not None:
            files[f.get("id")] = f.find("pathurl").text
    tracks = seq.findall("media/audio/track")
    best = max(tracks, key=lambda t: len(t.findall("clipitem")))
    clips, t = [], 0
    for el in best:
        if el.tag == "clipitem":
            a, b = int(el.find("in").text), int(el.find("out").text)
            start = int(el.find("start").text)
            fid = el.find("file").get("id")
            if start > t and clips and clips[-1]["file"] == files[fid] and clips[-1]["out"] + (start - t) == a:
                # 对白里挖空的一小截（哔声）：画面那条轨是连着的，剪辑师看到的是一整段，补上
                clips[-1]["out"] = b
                t = start + b - a
                continue
            if start >= 0:
                t = start
            clips.append({"rec": t, "in": a, "out": b, "file": files[fid]})
            t += b - a
        elif el.tag == "generatoritem" or el.tag == "gap":
            pass
    # OTIO 写出来的 start 可能是 -1（按先后接着排），上面按时长累加；哔声留空处有 <start>
    # 导入时带进来的序列标记（段落、标题……）：剪辑软件会一直留着、跟着片段走，导出时再写出去
    marks = []
    for mk in seq.findall("marker"):
        r = int(mk.find("in").text)
        c = next((c for c in clips if c["rec"] <= r < c["rec"] + c["out"] - c["in"]), None)
        if c is not None:
            marks.append({"src_f": c["in"] + r - c["rec"], "name": mk.findtext("name") or "",
                          "comment": mk.findtext("comment") or ""})
    return name, fps, clips, marks


def merge(clips):
    """原素材首尾相接的片段并起来（剪辑师看到的是一整段）。"""
    out = []
    for c in clips:
        if out and out[-1]["out"] == c["in"] and out[-1]["file"] == c["file"]:
            out[-1]["out"] = c["out"]
        else:
            out.append(dict(c))
    return out


def relayout(clips):
    t = 0
    for c in clips:
        c["rec"] = t
        t += c["out"] - c["in"]
    return clips


def find(clips, f):
    for i, c in enumerate(clips):
        if c["in"] <= f < c["out"]:
            return i
    raise SystemExit(f"原素材第 {f} 帧不在时间线上")


def split_at(clips, f):
    """在原素材第 f 帧处剃刀（f 在某个片段中间才切）。"""
    for i, c in enumerate(clips):
        if c["in"] < f < c["out"]:
            a, b = dict(c), dict(c)
            a["out"] = f
            b["in"] = f
            clips[i:i + 1] = [a, b]
            return


def apply(clips, edits, fps, snap, carried=()):
    marks = [{"at_src": m["src_f"] / fps, "name": m["name"], "comment": m["comment"]} for m in carried]
    clips = merge(clips)
    for e in edits:
        F = lambda s: round(snap(s) * fps)
        if e["do"] == "delete":
            a, b = F(e["src"][0]), F(e["src"][1])
            split_at(clips, a)
            split_at(clips, b)
            clips = [c for c in clips if not (a <= c["in"] and c["out"] <= b)]
        elif e["do"] == "move":
            a, b = F(e["src"][0]), F(e["src"][1])
            split_at(clips, a)
            split_at(clips, b)
            block = [c for c in clips if a <= c["in"] and c["out"] <= b]
            clips = [c for c in clips if c not in block]
            if e["to_src"] == "start":
                pos = 0
            else:
                t = F(e["to_src"])
                split_at(clips, t)
                pos = find(clips, t)
            clips[pos:pos] = block
        elif e["do"] == "trim_in":
            i = find(clips, round(e["at_src"] * fps))
            clips[i]["in"] = F(e["new_in"])
        elif e["do"] == "trim_out":
            i = find(clips, round(e["at_src"] * fps))
            clips[i]["out"] = F(e["new_out"])
        elif e["do"] == "marker":
            marks.append(e)
        relayout(clips)
    out_marks = []
    for m in marks:
        f = round(m["at_src"] * fps)
        try:
            i = find(clips, f)
        except SystemExit:
            if m.get("carried_only_if_kept"):
                continue
            # 原来的标记所在那截被剪掉了：软件里序列标记还留在原地，挪到最近还在的那个片段上
            i = min(range(len(clips)), key=lambda k: min(abs(clips[k]["in"] - f), abs(clips[k]["out"] - f)))
            f = clips[i]["in"] if abs(clips[i]["in"] - f) <= abs(clips[i]["out"] - f) else clips[i]["out"] - 1
        out_marks.append({"rec": clips[i]["rec"] + f - clips[i]["in"], "name": m["name"], "comment": m.get("comment", "")})
    return clips, out_marks


# ---------------- 写：PR 风格 FCP7 XML ----------------

def sub(parent, tag, text=None, **attrs):
    el = ET.SubElement(parent, tag, **attrs)
    if text is not None:
        el.text = str(text)
    return el


def rate(parent, fps):
    r = sub(parent, "rate")
    sub(r, "timebase", fps)
    sub(r, "ntsc", "FALSE")


def write_premiere(path: Path, name: str, fps: int, clips, marks, media_frames: int):
    root = ET.Element("xmeml", version="4")
    seq = sub(root, "sequence", id="sequence-1", explodedTracks="true")
    sub(seq, "uuid", str(uuid.uuid4()))
    total = clips[-1]["rec"] + clips[-1]["out"] - clips[-1]["in"]
    sub(seq, "duration", total)
    rate(seq, fps)
    sub(seq, "name", name)
    media = sub(seq, "media")
    v = sub(media, "video")
    fmt = sub(sub(v, "format"), "samplecharacteristics")
    rate(fmt, fps)
    sub(fmt, "width", 1280)
    sub(fmt, "height", 720)
    vt = sub(v, "track")
    a = sub(media, "audio")
    at = sub(a, "track")
    url = clips[0]["file"]
    fname = urllib.parse.unquote(url.rsplit("/", 1)[-1])
    n = len(clips)
    for k, c in enumerate(clips):
        for kind, tr, cid, other in (("video", vt, k + 1, n + k + 1), ("audio", at, n + k + 1, k + 1)):
            ci = sub(tr, "clipitem", id=f"clipitem-{cid}")
            sub(ci, "masterclipid", "masterclip-1")
            sub(ci, "name", fname)
            sub(ci, "enabled", "TRUE")
            sub(ci, "duration", media_frames)
            rate(ci, fps)
            sub(ci, "start", c["rec"])
            sub(ci, "end", c["rec"] + c["out"] - c["in"])
            sub(ci, "in", c["in"])
            sub(ci, "out", c["out"])
            sub(ci, "pproTicksIn", c["in"] * 254016000000 // fps)
            sub(ci, "pproTicksOut", c["out"] * 254016000000 // fps)
            if k == 0 and kind == "video":
                f = sub(ci, "file", id="file-1")
                sub(f, "name", fname)
                sub(f, "pathurl", url)
                rate(f, fps)
                sub(f, "duration", media_frames)
                tc = sub(f, "timecode")
                rate(tc, fps)
                sub(tc, "string", "00:00:00:00")
                sub(tc, "frame", 0)
                sub(tc, "displayformat", "NDF")
                fm = sub(f, "media")
                sub(fm, "video")
                sub(sub(fm, "audio"), "channelcount", 2)
            else:
                sub(ci, "file", id="file-1")
            if kind == "audio":
                st = sub(ci, "sourcetrack")
                sub(st, "mediatype", "audio")
                sub(st, "trackindex", 1)
            for lk_id, mt in ((min(cid, other), "video"), (max(cid, other), "audio")):
                lk = sub(ci, "link")
                sub(lk, "linkclipref", f"clipitem-{lk_id}")
                sub(lk, "mediatype", mt)
                sub(lk, "trackindex", 1)
                sub(lk, "clipindex", k + 1)
    for m in marks:
        mk = sub(seq, "marker")
        sub(mk, "comment", m["comment"])
        sub(mk, "name", m["name"])
        sub(mk, "in", m["rec"])
        sub(mk, "out", -1)
    ET.indent(root, "\t")
    path.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + ET.tostring(root, encoding="unicode"),
                    encoding="utf-8")


# ---------------- 写：Final Cut 风格 FCPXML ----------------

def write_fcpxml(path: Path, name: str, fps: int, clips, marks, media_frames: int):
    T = lambda f: "0s" if f == 0 else f"{f}/{fps}s"
    root = ET.Element("fcpxml", version="1.10")
    res = sub(root, "resources")
    sub(res, "format", id="r1", name=f"FFVideoFormat720p{fps}", frameDuration=f"1/{fps}s", width="1280", height="720")
    url = clips[0]["file"]
    asset = sub(res, "asset", id="r2", name=Path(urllib.parse.unquote(url)).stem, start="0s", duration=T(media_frames),
                hasVideo="1", hasAudio="1", format="r1", audioSources="1", audioChannels="2")
    sub(asset, "media-rep", kind="original-media", src=url)
    ev = sub(sub(root, "library"), "event", name="11-25 精修")
    seq = sub(sub(ev, "project", name=name), "sequence", format="r1", tcStart="0s", tcFormat="NDF",
              audioLayout="stereo", audioRate="48k")
    spine = sub(seq, "spine")
    els = []
    for c in clips:
        el = sub(spine, "asset-clip", ref="r2", offset=T(c["rec"]), name=asset.get("name"),
                 start=T(c["in"]), duration=T(c["out"] - c["in"]), tcFormat="NDF")
        els.append((c, el))
    for m in marks:
        c, el = next((c, el) for c, el in els if c["rec"] <= m["rec"] < c["rec"] + c["out"] - c["in"])
        sub(el, "marker", start=T(c["in"] + m["rec"] - c["rec"]), duration=f"1/{fps}s", value=m["name"],
            note=m.get("comment") or "")
    ET.indent(root, "    ")
    path.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + ET.tostring(root, encoding="unicode"),
                    encoding="utf-8")


# ---------------- 写：CMX3600 EDL ----------------

def tc(f, fps):
    s, fr = divmod(f, fps)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}:{fr:02d}"


def write_edl(path: Path, name: str, fps: int, clips, marks):
    fname = urllib.parse.unquote(clips[0]["file"].rsplit("/", 1)[-1])
    lines = [f"TITLE: {name}", "FCM: NON-DROP FRAME", ""]
    for k, c in enumerate(clips, 1):
        rs, re_ = c["rec"], c["rec"] + c["out"] - c["in"]
        lines.append(f"{k:03d}  AX       AA/V  C        {tc(c['in'], fps)} {tc(c['out'], fps)} {tc(rs, fps)} {tc(re_, fps)}")
        lines.append(f"* FROM CLIP NAME: {fname}")
        for m in marks:
            if rs <= m["rec"] < re_:
                lines.append(f"* LOC: {tc(m['rec'], fps)} RED     {m['name']}")
        lines.append("")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("xml")
    ap.add_argument("edits")
    ap.add_argument("outdir")
    ap.add_argument("--sentences", help="sentences.json：下刀吸到字和字之间的停顿正中")
    ap.add_argument("--name", help="导出时的序列名（默认沿用原来的）")
    a = ap.parse_args()
    name, fps, clips, carried = read_dialogue(Path(a.xml))
    gaps = []
    if a.sentences:
        toks = [(t[1], t[2]) for s in json.loads(Path(a.sentences).read_text(encoding="utf-8")) for t in s["tokens"]]
        gaps = [(x[1] + y[0]) / 2 for x, y in zip(toks, toks[1:])]

    def snap(t):
        if not gaps:
            return t
        import bisect
        i = bisect.bisect_left(gaps, t)
        return min(gaps[max(0, i - 1):i + 1], key=lambda g: abs(g - t))

    edits = json.loads(Path(a.edits).read_text(encoding="utf-8"))
    out, marks = apply(clips, edits, fps, snap, carried)
    od = Path(a.outdir)
    od.mkdir(parents=True, exist_ok=True)
    media_frames = max(c["out"] for c in clips) + fps * 60
    nm = a.name or name
    write_premiere(od / "PR导出.xml", nm, fps, out, marks, media_frames)
    write_fcpxml(od / "FinalCut导出.fcpxml", nm, fps, out, marks, media_frames)
    write_edl(od / "达芬奇导出.edl", nm, fps, out, marks)
    before = sum(c["out"] - c["in"] for c in merge(clips))
    after = sum(c["out"] - c["in"] for c in out)
    print(f"改前 {before / fps:.1f} 秒 {len(merge(clips))} 段 → 改后 {after / fps:.1f} 秒 {len(out)} 段，"
          f"标记 {len(marks)} 个（原有 {len(carried)} 个跟着片段走，删掉那截上的跟着没了）")
    for e in edits:
        print("  ", json.dumps(e, ensure_ascii=False))
    print(f"写出：{od}/PR导出.xml、FinalCut导出.fcpxml、达芬奇导出.edl")


if __name__ == "__main__":
    sys.exit(main())
