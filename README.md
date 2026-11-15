# talkcut · AI 访谈剪辑台

像用剪映一样用大白话剪访谈：「这句删掉」「把讲创业那段提前」「这里切嘉宾机位」「压到 18 分钟」「按样片的节奏来」。
AI（Claude Code）读文字稿做决定，**只通过 talkcut 命令**改同一条时间线；每次修改存一版、能撤回；每次修改自动更新剪映草稿。

全部跑在自己的电脑上：转写（FunASR）在本地，剪辑台在本地，AI 用自己的 Claude 账号。

- 给使用者的说明：[docs/上手说明.md](docs/上手说明.md)
- 给 AI 的说明（技能）：[skill/talkcut/SKILL.md](skill/talkcut/SKILL.md)
- 安装：Mac 双击 `install/install-mac.command`；Windows 双击 `install/install-windows.bat`

## 组成（版本都锁定在 uv.lock）

| 部分 | 用的开源工程 | 版本 |
|---|---|---|
| 中文转写 + 说话人 | FunASR（paraformer-zh / fsmn-vad / ct-punc / cam++） | 1.4.26，模型 v2.0.4 / v2.0.2 |
| 剪映草稿 | pyJianYingDraft | 0.3.1 |
| PR / 达芬奇时间线 | OpenTimelineIO + otio-fcp-adapter | 0.18.1 / 1.0.0 |
| 剪辑规矩、看剪点画面 | browser-use/video-use（timeline_view.py 原样收录） | 43cfc566 |
| 视频处理 | ffmpeg（static-ffmpeg 下载） | 8.0 |
| Python / 包管理 | CPython 3.11 + uv | 3.11.x / 0.13.8 |
| AI 剪辑师 | Claude Code（官方安装脚本） | 最新 |

## 目录

```
src/talkcut/      剪辑台程序（cli 命令、时间线、操作、导出、渲染、转写、对齐、样片拆解）
skill/talkcut/    给 AI 的技能说明 + 各工具原始文档（reference/）
templates/        放进每个素材文件夹的 CLAUDE.md
install/          一键安装（Mac / Windows）
tests/            test_core.py（逻辑自测）、smoke.sh（从头跑通）、fixtures/样例访谈.mp4
.github/workflows 干净 Mac / Windows / Linux 虚拟机上的安装验证
```

样例素材：`tests/fixtures/样例访谈.mp4` 截自 极客湾Geekerwan《采访vivo & MediaTek研发大佬：蓝厂与天玑合作背后的故事》（CC BY 3.0，经 Wikimedia Commons）。
