"""用样例访谈生成一份「达芬奇PR交付包」（跳过转写，用缓存的句子表），给达芬奇导入验证用。

用法：python tests/resolve_pack.py <空的工作目录>   → 打印交付包路径
有删句、挪段、两个机位（B 是虚拟近景）、段间叠化、配乐、人名条/标题标记、字幕。
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
work = Path(sys.argv[1]).resolve()
shutil.rmtree(work, ignore_errors=True)
work.mkdir(parents=True)
shutil.copy(HERE / "fixtures" / "样例访谈.mp4", work / "样例访谈.mp4")


def tc(*args):
    print("$ talkcut", *args, flush=True)
    return subprocess.run([sys.executable, "-m", "talkcut.cli", *args], cwd=work, check=True,
                          capture_output=True, text=True).stdout


(work / "草稿").mkdir()
tc("init", "样例访谈.mp4", "--name", "达芬奇导入测试", "--draft-dir", str(work / "草稿"))
proj = work / "剪辑工程"
shutil.copy(HERE / "fixtures" / "样例访谈.sentences.json", proj / "sentences.json")
cfg = json.loads((proj / "project.json").read_text(encoding="utf-8"))
cfg["speakers"] = {"S0": {"name": "主持", "camera": "A", "role": "测试头衔"}, "S1": {"name": "嘉宾", "camera": "B"}}
(proj / "project.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
tc("cameras", "add", "B", "样例访谈.mp4", "--zoom", "1.4", "--cy", "0.42")
tc("keep-all", "-m", "整条放进来")
tc("fillers", "-m", "去语气词")
tc("delete", "S0003", "-m", "删一句")
tc("split", "S0010", "--name", "第二段", "-m", "分段")
tc("move", "段2", "--before", "段1", "-m", "挪段")
tc("transition", "段间", "叠化", "-m", "段间转场")
tc("namecards", "-m", "人名条")
tc("title", "这一句是金句", "--at", "S0012", "--style", "金句", "-m", "金句")
tc("bgm", "样例访谈.mp4", "--volume", "0.1", "-m", "配乐")
out = tc("xml")
print(out)
pack = next(Path(l.split("：", 1)[1].strip()) for l in out.splitlines() if "交付包" in l)
print("PACK=" + str(pack))
