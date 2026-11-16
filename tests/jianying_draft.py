"""在一台装了剪映的电脑上，用样例访谈生成一份带全套包装的剪映草稿（跳过转写，用缓存的句子表）。

用法：python tests/jianying_draft.py <空的工作目录> <剪映草稿文件夹>
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
work, drafts = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
shutil.rmtree(work, ignore_errors=True)
work.mkdir(parents=True)
shutil.copy(HERE / "fixtures" / "样例访谈.mp4", work / "样例访谈.mp4")


def tc(*args):
    print("$ talkcut", *args, flush=True)
    subprocess.run([sys.executable, "-m", "talkcut.cli", *args], cwd=work, check=True)


tc("init", "样例访谈.mp4", "--name", "剪映打开测试", "--draft-dir", str(drafts))
proj = work / "剪辑工程"
shutil.copy(HERE / "fixtures" / "样例访谈.sentences.json", proj / "sentences.json")
cfg = json.loads((proj / "project.json").read_text(encoding="utf-8"))
cfg["speakers"] = {"S0": {"name": "主持", "camera": "A", "role": "测试头衔"}, "S1": {"name": "嘉宾", "camera": "B"}}
(proj / "project.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
tc("cameras", "add", "B", "样例访谈.mp4", "--zoom", "1.4", "--cy", "0.42")
tc("keep-all", "-m", "整条放进来")
tc("fillers", "-m", "去语气词")
tc("split", "S0010", "--name", "第二段", "-m", "分段")
tc("transition", "段间", "叠化", "-m", "段间转场")
tc("filter", "暖食", "--strength", "50", "-m", "调暖")
tc("grade", "--saturation", "0.08", "-m", "颜色浓一点")
tc("namecards", "-m", "人名条")
tc("title", "样例访谈", "--at", "段1", "--style", "章节", "-m", "章节标题")
tc("title", "这一句是金句", "--at", "S0012", "--style", "金句", "-m", "金句")
tc("zoom", "S0003", "-m", "推近")
tc("effect", "暗角", "S0004", "-m", "暗角")
tc("bgm", "样例访谈.mp4", "--volume", "0.1", "-m", "配乐")
tc("fade", "--in", "1", "--out", "1.5", "-m", "淡入淡出")
tc("subtitle-style", "--font", "思源中宋", "--border", "-m", "字幕字体")
tc("fx")
print("草稿：", (proj / "输出" / "剪映草稿位置.txt").read_text(encoding="utf-8"))
