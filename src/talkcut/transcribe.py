"""中文转写：FunASR（Paraformer 中文模型 + FSMN 断句 + CT 标点 + CAM++ 说话人）。

只在这里调用 FunASR。结果按音频指纹缓存在 剪辑工程/转写/，同一个文件永远不转第二遍。
输出统一的句子表 sentences.json：
    [{"id": "S0001", "spk": "S0", "start": 1.23, "end": 4.56, "text": "……",
      "tokens": [["我", 1.23, 1.40], ["们", 1.40, 1.52], …]}]
token 是中文单字或一个英文词/数字，后面紧跟的标点并进 token 文本里（方便还原原文）。
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

from .project import Project, file_fingerprint, read_json, write_json

# 锁定的模型版本（ModelScope 上的名字和版本号），别换
MODELS = dict(
    model="paraformer-zh", model_revision="v2.0.4",
    vad_model="fsmn-vad", vad_model_revision="v2.0.4",
    punc_model="ct-punc", punc_model_revision="v2.0.4",
    spk_model="cam++", spk_model_revision="v2.0.2",
)

_PUNCT = set("，。！？、；：,.!?;:…—·「」『』“”‘’（）()《》〈〉【】[]-~～ \t\n")
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9'\.%+]*")


# 上面四个模型在 ModelScope 缓存里的文件夹名（下载完才有 model.pt / campplus_cn_common.bin）
MODEL_DIRS = [
    "speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch",
    "speech_fsmn_vad_zh-cn-16k-common-pytorch",
    "punc_ct-transformer_cn-en-common-vocab471067-large",
    "speech_campplus_sv_zh-cn_16k-common",
]


def model_cache() -> Path:
    import os

    base = os.environ.get("MODELSCOPE_CACHE") or str(Path.home() / ".cache" / "modelscope" / "hub")
    b = Path(base)
    return b / "models" / "iic" if (b / "models").exists() or not (b / "iic").exists() else b / "iic"


def models_ready() -> bool:
    root = model_cache()
    for d in MODEL_DIRS:
        p = root / d
        if not p.is_dir() or not any(f.suffix in (".pt", ".bin", ".onnx") and f.stat().st_size > 1_000_000 for f in p.iterdir()):
            return False
    return True


def _patch_umap_input():
    """FunASR 分说话人：片段 ≥2048 且没给人数时走 UMAP，它把 torch 张量直接交给 umap，
    numpy 2.x 认不出 torch.float32 就崩（11-23 转 38 分钟直播尾段实测）。先转成 numpy 再交。"""
    import numpy as np
    from funasr.models.campplus import cluster_backend as cb

    if getattr(cb.UmapHdbscan.__call__, "_talkcut_np", False):
        return
    orig = cb.UmapHdbscan.__call__

    def call(self, X):
        if hasattr(X, "detach"):
            X = X.detach().cpu().numpy()
        return orig(self, np.asarray(X, dtype=np.float32))

    call._talkcut_np = True
    cb.UmapHdbscan.__call__ = call


def load_model():
    from funasr import AutoModel  # 延迟导入，torch 很重

    _patch_umap_input()
    return AutoModel(**MODELS, disable_update=True, log_level="ERROR")


def _tokenize(text: str) -> list[str]:
    """把一句话切成 FunASR 时间戳对应的单位：中文按字，英文/数字按词；标点挂到前一个单位后面。"""
    toks: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch in _PUNCT:
            if toks:
                toks[-1] += ch if ch.strip() else ""
            i += 1
            continue
        m = _WORD.match(text, i)
        if m and m.group(0):
            toks.append(m.group(0))
            i = m.end()
            continue
        toks.append(ch)
        i += 1
    return toks


def _bare(tok: str) -> str:
    return "".join(c for c in tok if c not in _PUNCT)


def normalize(raw: dict, offset: float = 0.0) -> list[dict]:
    """FunASR 结果 → 统一句子表。"""
    out: list[dict] = []
    for si in raw.get("sentence_info", []):
        text = si["text"].strip()
        if not text:
            continue
        ts = si.get("timestamp") or []
        toks = _tokenize(text)
        s0, e0 = si["start"] / 1000 + offset, si["end"] / 1000 + offset
        if len(ts) == len(toks) and toks:
            tokens = [[t, a / 1000 + offset, b / 1000 + offset] for t, (a, b) in zip(toks, ts)]
        else:
            # 对不上就按字数均分（极少见，FunASR 把英文拆成子词时会这样）
            n = max(1, len(toks))
            step = (e0 - s0) / n
            tokens = [[t, s0 + k * step, s0 + (k + 1) * step] for k, t in enumerate(toks)]
        out.append({
            "spk": f"S{int(si.get('spk', 0))}",
            "start": round(tokens[0][1] if tokens else s0, 3),
            "end": round(tokens[-1][2] if tokens else e0, 3),
            "text": text,
            "tokens": [[t, round(a, 3), round(b, 3)] for t, a, b in tokens],
        })
    out.sort(key=lambda s: s["start"])
    for k, s in enumerate(out, 1):
        s["id"] = f"S{k:04d}"
    # id 放最前面，读着顺
    return [{"id": s["id"], **{k: v for k, v in s.items() if k != "id"}} for s in out]


def transcribe_file(proj: Project, audio_src: Path, *, speakers: int | None = None, hotwords: str = "") -> list[dict]:
    from . import media

    fp = file_fingerprint(audio_src)
    cache = proj.asr_dir / f"{fp}.json"
    raw = read_json(cache)
    if raw is None:
        wav = proj.asr_dir / f"{fp}.16k.wav"
        if not wav.exists():
            print(f"· 抽 16k 单声道音频：{audio_src.name}")
            media.extract_audio(audio_src, wav)
        print("· 加载 FunASR 模型…")
        model = load_model()
        t0 = time.time()
        print("· 开始转写（90 分钟素材在普通笔记本上大约 10–20 分钟）…")
        kw = {"batch_size_s": 300}
        if speakers:
            kw["preset_spk_num"] = speakers
        if hotwords:
            kw["hotword"] = hotwords
        res = model.generate(input=str(wav), **kw)
        raw = res[0]
        raw.pop("key", None)
        raw["_meta"] = {"source": str(audio_src), "fingerprint": fp, "models": MODELS,
                        "seconds": round(time.time() - t0, 1), "speakers": speakers, "hotwords": hotwords}
        write_json(cache, raw)
        wav.unlink(missing_ok=True)
        print(f"· 转写完成，用时 {raw['_meta']['seconds']:.0f} 秒，已缓存：{cache.name}")
    else:
        print(f"· 用缓存的转写结果（{cache.name}），不重复转写")
    return normalize(raw)


def fmt_t(t: float) -> str:
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h):d}:{int(m):02d}:{s:04.1f}" if h >= 1 else f"{int(m):02d}:{s:04.1f}"


def write_script_md(proj: Project, sentences: list[dict]) -> Path:
    """全文稿：同一个人连着说的合成一段；每句前面带编号。这是 AI 读稿剪辑的主视图。"""
    cfg = proj.config()
    names = {k: v.get("name") or k for k, v in cfg.get("speakers", {}).items()}
    lines = [f"# 全文稿 · {cfg.get('name', '')}", "",
             "每句前的 [S0001] 是句子编号，剪辑命令都用它指代句子。段首是原素材时间（时:分:秒）。", ""]
    para: list[dict] = []

    def flush():
        if not para:
            return
        spk = para[0]["spk"]
        lines.append(f"### {fmt_t(para[0]['start'])}–{fmt_t(para[-1]['end'])}  {names.get(spk, spk)}（{spk}）")
        lines.append(" ".join(f"[{s['id']}]{s['text']}" for s in para))
        lines.append("")

    for s in sentences:
        if para and (s["spk"] != para[-1]["spk"] or s["start"] - para[-1]["end"] > 3.0 or len(para) >= 12):
            flush()
            para = []
        para.append(s)
    flush()
    proj.script_md.write_text("\n".join(lines), encoding="utf-8")
    return proj.script_md


def run_transcribe(proj: Project, speakers: int | None, hotwords: str) -> None:
    cfg = proj.config()
    src = Path(cfg["master_audio"])
    sents = transcribe_file(proj, src, speakers=speakers, hotwords=hotwords)
    write_json(proj.sentences_path, sents)
    # 第一次见到的说话人登记进工程
    spk = cfg.setdefault("speakers", {})
    for s in sents:
        spk.setdefault(s["spk"], {"name": s["spk"], "camera": None})
    proj.save_config(cfg)
    write_script_md(proj, sents)
    dur = sents[-1]["end"] if sents else 0
    print(f"· {len(sents)} 句，{len(spk)} 个说话人，覆盖 {fmt_t(dur)}。全文稿：{proj.script_md}")


if __name__ == "__main__":  # 调试用
    print(_tokenize(sys.argv[1]))
