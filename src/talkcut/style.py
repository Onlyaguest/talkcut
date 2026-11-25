"""样片拆解：把一条「用户认可的成片」量化成节奏数字，写成 样片风格.md，给 AI 读、照着定参数。

只量能量化的：镜头长度、语速、停顿、换人频率、每段长度、开头怎么起。
「风格」本身（先抛冲突还是先讲来历、金句留整句…）由 AI 读样片稿子后用大白话写进同一个文件，再请用户确认。
"""
from __future__ import annotations

import re
import statistics as stats
from pathlib import Path

from . import media
from .project import Project, write_json
from .transcribe import fmt_t, transcribe_file


def scene_cuts(path: Path, threshold: float = 0.3) -> list[float]:
    """用 ffmpeg 的场景变化检测找剪点（在 360p 上跑，快）。"""
    p = media.run(["-i", str(path), "-an", "-vf", f"scale=-2:360,select='gt(scene,{threshold})',showinfo",
                   "-f", "null", "-"], quiet=False)
    return [float(x) for x in re.findall(r"pts_time:([\d.]+)", p.stderr)]


def _q(xs: list[float]) -> str:
    if not xs:
        return "—"
    xs = sorted(xs)
    pick = lambda q: xs[min(len(xs) - 1, int(q * len(xs)))]
    return f"中位 {stats.median(xs):.1f}，四分位 {pick(0.25):.1f}–{pick(0.75):.1f}"


def analyze(proj: Project, sample: Path) -> Path:
    inf = media.info(sample)
    dur = inf["duration"]
    print(f"· 样片 {sample.name}：{fmt_t(dur)}")
    cuts = scene_cuts(sample) if inf["has_video"] else []
    shots = [b - a for a, b in zip([0.0] + cuts, cuts + [dur])]
    sents = transcribe_file(proj, sample)
    chars = sum(len(re.sub(r"\W", "", s["text"])) for s in sents)
    speech = sum(s["end"] - s["start"] for s in sents)
    gaps_same, gaps_switch, turns = [], [], []
    turn_start = sents[0]["start"] if sents else 0
    for a, b in zip(sents, sents[1:]):
        g = b["start"] - a["end"]
        if b["spk"] == a["spk"]:
            gaps_same.append(g)
        else:
            gaps_switch.append(g)
            turns.append(a["end"] - turn_start)
            turn_start = b["start"]
    if sents:
        turns.append(sents[-1]["end"] - turn_start)
    inner = []
    for s in sents:
        tk = s["tokens"]
        inner += [b[1] - a[2] for a, b in zip(tk, tk[1:]) if b[1] - a[2] > 0.25]
    share: dict[str, float] = {}
    for s in sents:
        share[s["spk"]] = share.get(s["spk"], 0) + s["end"] - s["start"]

    rec = {
        "max_pause": round(min(1.2, max(0.3, (stats.median(gaps_same) if gaps_same else 0.6) * 1.3)), 2),
        "min_shot": round(max(1.2, (stats.median(shots) if shots else 4.0) * 0.4), 1),
        "pad_out": 0.12 if (chars / max(speech, 1) * 60) < 260 else 0.08,
    }
    head = " ".join(s["text"] for s in sents if s["start"] < 60)
    lines = [
        f"# 样片风格 · {sample.name}", "",
        "## 量出来的数字（程序自动算）", "",
        f"- 总时长 {fmt_t(dur)}；说话占 {speech / max(dur, 1):.0%}",
        f"- 镜头数 {len(shots)}，平均每分钟切 {len(shots) / max(dur / 60, 1e-6):.1f} 次；镜头长度（秒）{_q(shots)}",
        f"- 语速 {chars / max(speech, 1) * 60:.0f} 字/分钟（只算说话的时间）",
        f"- 同一人句间停顿（秒）{_q(gaps_same)}；换人时的停顿（秒）{_q(gaps_switch)}",
        f"- 句内超过 0.25 秒的停顿 {len(inner)} 处，每分钟 {len(inner) / max(dur / 60, 1e-6):.1f} 处（越少说明气口剪得越狠）",
        f"- 每次轮到一个人说，连续说（秒）{_q(turns)}",
        "- 说话占比：" + "，".join(f"{k} {v / max(speech, 1):.0%}" for k, v in sorted(share.items())),
        "", "## 建议参数（AI 用 talkcut set 设进时间线前，先跟用户确认）", "",
        "```", *[f"{k}={v}" for k, v in rec.items()], "```", "",
        "## 开头 60 秒说了什么（看它怎么起头）", "", head or "（没识别到说话）", "",
        "## 结构和审美（AI 读完样片稿子后用大白话补在这里，请用户确认）", "",
        "- 开场：", "- 段落顺序：", "- 留什么 / 删什么：", "- 机位习惯：", "- 结尾：", "",
    ]
    out = proj.root / "样片风格.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    write_json(proj.root / "样片_句子.json", sents)
    print(f"· 写好了：{out}（样片全文在 样片_句子.json）")
    return out
