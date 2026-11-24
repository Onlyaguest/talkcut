"""剪辑工程：一个文件夹，里面放工程设置、转写缓存、每一版时间线（可撤回）。

目录（都在 <素材目录>/剪辑工程/ 下，原素材只读）：
    project.json        工程设置：机位、主音轨、说话人、画布、草稿位置
    转写/               FunASR 原始结果缓存（按文件内容指纹，不重复转写）
    sentences.json      统一格式的句子表（S0001…，带逐字时间戳和说话人）
    稿子.md             给 AI 和人读的全文稿（按说话人分段，带句子编号）
    版本/0001.json …    每一次修改存一版；undo / redo 只是移动指针
    state.json          当前版本指针
    代理/               低清代理文件
    输出/               预览 mp4、字幕、XML、剪辑单
    剪映草稿/           Linux 上或找不到剪映时，草稿生成在这里
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
from pathlib import Path
from typing import Any

PROJECT_DIRNAME = "剪辑工程"

DEFAULT_SETTINGS: dict[str, Any] = {
    "max_pause": 0.8,      # 同一段连续说话里，停顿超过这个秒数就压到这个秒数（去气口）
    "pad_in": 0.06,        # 剪点前留白（秒），video-use 的工作区间 0.03–0.2
    "pad_out": 0.12,       # 剪点后留白（秒）
    "section_gap": 0.0,    # 段与段之间（含钩子之后）留多长的口气（秒）；用原素材里那句前后的真实停顿，不垫静音
    "min_shot": 4.0,       # 机位最短停留（秒），短于这个的插话不切机位（长访谈 4–6 秒，见 访谈剪辑SOP）
    "switch_lead": 0.15,   # 换人说话时提前多少秒切机位
    "wide_camera": None,   # 全景机位名；设了以后，单人长镜头会穿插全景
    "wide_max_shot": 0,    # 单个镜头超过这个秒数就穿插全景（0=不穿插）
    "subtitles": True,     # 剪映草稿里要不要带字幕轨
    "sub_max_chars": 18,   # 字幕每条最多字数
    "target_minutes": None,
    "host_min": 0.2,       # 每段主持人说话时长占比的下限，低于就在 status 里报警（不足 30 秒的段不查；0 = 不查）
}


def now() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def file_fingerprint(path: Path) -> str:
    """大文件指纹：大小 + 头尾各 4MB 的哈希。够判断文件有没有换。"""
    st = path.stat()
    h = hashlib.sha1(str(st.st_size).encode())
    with open(path, "rb") as f:
        h.update(f.read(4 << 20))
        if st.st_size > 8 << 20:
            f.seek(-(4 << 20), os.SEEK_END)
            h.update(f.read())
    return h.hexdigest()[:16]


class Project:
    def __init__(self, root: Path):
        self.root = root

    # ---------- 定位 ----------
    @classmethod
    def find(cls, start: str | Path | None = None) -> "Project":
        env = os.environ.get("TALKCUT_PROJECT")
        p = Path(start or env or os.getcwd()).resolve()
        for cand in [p, *p.parents]:
            if (cand / "project.json").exists() and cand.name == PROJECT_DIRNAME:
                return cls(cand)
            if (cand / PROJECT_DIRNAME / "project.json").exists():
                return cls(cand / PROJECT_DIRNAME)
        raise SystemExit("这里没有剪辑工程。先在素材文件夹里运行：talkcut init <主视频或主音轨>")

    # ---------- 路径 ----------
    @property
    def config_path(self) -> Path: return self.root / "project.json"
    @property
    def sentences_path(self) -> Path: return self.root / "sentences.json"
    @property
    def script_md(self) -> Path: return self.root / "稿子.md"
    @property
    def versions_dir(self) -> Path: return self.root / "版本"
    @property
    def state_path(self) -> Path: return self.root / "state.json"
    @property
    def out_dir(self) -> Path: return self.root / "输出"
    @property
    def proxy_dir(self) -> Path: return self.root / "代理"
    @property
    def asr_dir(self) -> Path: return self.root / "转写"

    # ---------- 配置 ----------
    def config(self) -> dict:
        return read_json(self.config_path)

    def save_config(self, cfg: dict) -> None:
        write_json(self.config_path, cfg)

    def sentences(self) -> list[dict]:
        s = read_json(self.sentences_path)
        if s is None:
            raise SystemExit("还没转写。先运行：talkcut transcribe")
        return s

    # ---------- 版本 ----------
    def state(self) -> dict:
        return read_json(self.state_path, {"head": 0, "top": 0})

    def version_path(self, n: int) -> Path:
        return self.versions_dir / f"{n:04d}.json"

    def current(self) -> dict:
        st = self.state()
        if st["head"] == 0:
            raise SystemExit("时间线还是空的。先做粗剪：talkcut rough <方案.json>，或 talkcut keep-all")
        return read_json(self.version_path(st["head"]))

    def timeline(self) -> dict:
        return self.current()["timeline"]

    def commit(self, timeline: dict, message: str, ops: list[dict]) -> int:
        st = self.state()
        n = st["head"] + 1
        write_json(self.version_path(n), {
            "version": n, "time": now(), "message": message, "ops": ops, "timeline": timeline,
            "parent": st["head"],
        })
        # 撤回之后又做了新修改：之前被撤回的那几版作废（文件留着，不再能 redo）
        write_json(self.state_path, {"head": n, "top": n})
        return n

    def undo(self, steps: int = 1) -> int:
        st = self.state()
        if st["head"] - steps < 1:
            raise SystemExit("已经撤回到第一版了，不能再撤。")
        st["head"] -= steps
        write_json(self.state_path, st)
        return st["head"]

    def redo(self, steps: int = 1) -> int:
        st = self.state()
        if st["head"] + steps > st["top"]:
            raise SystemExit("没有可以重做的了。")
        st["head"] += steps
        write_json(self.state_path, st)
        return st["head"]

    def checkout(self, n: int) -> int:
        """回到第 n 版（作为一次新修改记下来，所以还能再撤回）。"""
        st = self.state()
        target = read_json(self.version_path(n))
        if target is None or not 1 <= n <= st["top"]:
            raise SystemExit(f"没有第 {n} 版（现在有第 1–{st['top']} 版）。")
        if n == st["head"]:
            raise SystemExit(f"现在就是第 {n} 版。")
        if n > st["head"]:
            # 刚撤回的版本：直接重做过去，不另存一版，原来的说明也保留
            st["head"] = n
            write_json(self.state_path, st)
            return n
        return self.commit(target["timeline"], f"回到第 {n} 版", [{"op": "checkout", "version": n}])

    def history(self) -> list[dict]:
        st = self.state()
        out = []
        n = st["top"]
        for i in range(1, n + 1):
            v = read_json(self.version_path(i))
            if v:
                out.append({"version": i, "time": v["time"], "message": v["message"],
                            "current": i == st["head"], "undone": i > st["head"]})
        return out
