"""删字之后复核：把这句删前、删后的声音从主音轨拼出来，FunASR 各转一遍，听听删干净没有。

为什么要复核：FunASR 的字级时间戳在有些地方会整体偏 0.3–0.4 秒（11-24 对谈版实测，S1351「那那」：
时间戳上的第一个「那」其实是上一句「了」的尾巴和停顿），只按时间戳删，口吃还在，还可能剪掉旁边的字。
所以规则删完再听一遍：还听得到口吃、或者比删前错得明显多（剪坏了字）的，那一处保持原样，列出来给人看。
"""
from __future__ import annotations

import difflib
import re
import tempfile
from pathlib import Path

from . import media

PAD = 0.04          # 拼声音时每段两头多留一点，免得复核时自己把字剪掉
WORSE = 0.12        # 删后的转写比删前错得多这么多（相似度），就算剪坏了


def _bare(s: str) -> str:
    return re.sub(r"[^\w]", "", s).lower()


def _ranges(toks: list, keep: list[int]) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    prev = None
    for k in keep:
        a, b = float(toks[k][1]) - PAD, float(toks[k][2]) + PAD
        if prev is not None and k == prev + 1 and out:
            out[-1][1] = b
        else:
            if out and a < out[-1][1]:
                a = out[-1][1]
            out.append([max(0.0, a), b])
        prev = k
    return [(a, b) for a, b in out if b > a]


def _render(audio: str, ranges: list[tuple[float, float]], dest: Path) -> None:
    # 每段单独 -ss 跳过去读（快），再拼起来；用 atrim 会从头解码整条素材，90 分钟素材一句要好几秒
    args: list[str] = []
    for a, b in ranges:
        args += ["-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", audio]
    graph = "".join(f"[{i}:a]aresample=16000,aformat=channel_layouts=mono[a{i}];" for i in range(len(ranges)))
    graph += "".join(f"[a{i}]" for i in range(len(ranges))) + f"concat=n={len(ranges)}:v=0:a=1[o]"
    media.run(args + ["-filter_complex", graph, "-map", "[o]", "-ac", "1", "-ar", "16000", str(dest)])


def check_stutters(audio: str, idx, tl: dict, hits: list[dict], log=print) -> list[dict]:
    """返回没删干净的那几处（hits 的子集）。每句只拼两段声音、转两遍。"""
    from .checks import _kept
    from .transcribe import MODELS

    from funasr import AutoModel  # 延迟导入，torch 很重

    model = AutoModel(model=MODELS["model"], model_revision=MODELS["model_revision"], disable_update=True, log_level="ERROR")

    def asr(wav: Path) -> str:
        return "".join(r.get("text", "") for r in model.generate(input=str(wav), disable_pbar=True)).replace(" ", "")

    by_sid: dict[str, list[dict]] = {}
    for h in hits:
        by_sid.setdefault(h["sid"], []).append(h)
    bad: list[dict] = []
    with tempfile.TemporaryDirectory() as td:
        for n, (sid, hs) in enumerate(by_sid.items(), 1):
            toks = idx.by_id[sid]["tokens"]
            before = _kept(tl, sid, idx)
            drop = {k for h in hs for k in h["idx"]}
            after = [k for k in before if k not in drop]
            wb, wa = Path(td) / f"{sid}_b.wav", Path(td) / f"{sid}_a.wav"
            _render(audio, _ranges(toks, before), wb)
            _render(audio, _ranges(toks, after), wa)
            gb, ga = _bare(asr(wb)), _bare(asr(wa))
            want_b = _bare("".join(str(toks[k][0]) for k in before))
            want_a = _bare("".join(str(toks[k][0]) for k in after))
            sb = difflib.SequenceMatcher(None, want_b, gb).ratio()
            sa = difflib.SequenceMatcher(None, want_a, ga).ratio()
            broke = sa < sb - WORSE
            for h in hs:
                unit = _bare(h["unit"])
                left = ga.count(unit * 2) > want_a.count(unit * 2)
                if broke or left:
                    bad.append(dict(h, heard=ga, why="还听得到口吃" if left else "删完字被剪坏了"))
            if n % 10 == 0:
                log(f"  复核 {n}/{len(by_sid)} 句…")
    return bad
