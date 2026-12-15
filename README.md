# talkcut · AI 访谈剪辑台

> Talk to an AI like you talk to an editor — "cut this line", "move the startup story up front", "get it down to 18 minutes" — and it edits one timeline, version by version, into a CapCut/JianYing draft. Export to DaVinci Resolve / Premiere / Final Cut, edit there, and **read your changes back** so the AI never overwrites them.

像用剪映一样用大白话剪访谈：「这句删掉」「把讲创业那段提前」「这里切嘉宾机位」「压到 18 分钟」「按样片的节奏来」。
AI（Claude Code）读文字稿做决定，**只通过 talkcut 命令**改同一条时间线；每次修改存一版、能撤回；每次修改自动更新剪映草稿。

全部跑在自己的电脑上：转写（FunASR）在本地，剪辑台在本地，AI 用你自己的 Claude 账号。

## 能做什么

- **转写分人**：中文逐字时间戳 + 说话人（FunASR，本地跑，不上传素材）。
- **大白话改时间线**：删句、删字、挪段、分段、切机位、去语气词、去口吃（带转写复核）、压时长；一句话一版，随时撤回 / 重做 / 回到某版。
- **剪映草稿**：画面按「谁说话切谁的机位」切好，加人名条、章节、金句、转场、滤镜、配乐、哔声，草稿双击就能在剪映里打开。
- **达芬奇 / PR / Final Cut 交付包**：FCP7 XML、FCPXML 1.11、OTIO、SRT 字幕，加一页「哪些带过去了」的说明。
- **改完读回来**（`talkcut import`）：在达芬奇 / PR / Final Cut 里删段、挪顺序、拖出入点、加标记，导出 XML / FCPXML / EDL / OTIO，剪辑台读回来，用大白话说清人改了哪几处，存成新的一版，并给这几处**上锁**——之后 AI 的修改要是会盖掉它们，整次修改不生效。
- **自动检查**：主持人占比、段开头虚词、口吃余量，每次 `status` 都报。
- **扒参考片**：贴抖音 / 小红书 / B 站链接，拆开场、节奏、包装，聊能仿什么。

剪映的草稿是加密的、剪映也没有导出时间线的功能，所以**剪映里手改的读不回来**（达芬奇 / PR / Final Cut 可以）。

## 上手

- 使用说明书（给剪辑的人）：[docs/上手说明.md](docs/上手说明.md)
- 给 AI 的说明（Claude Code 技能）：[skill/talkcut/SKILL.md](skill/talkcut/SKILL.md)
- 安装：Mac（M 芯片）右键打开 `install/install-mac.command`；Windows 双击 `install/install-windows.bat`。不需要管理员权限，装在 `~/talkcut-app` 一个文件夹里。
- 每月成本估算：[docs/每月成本.md](docs/每月成本.md)

开发者：

```bash
uv sync                      # Python 3.11，依赖全部锁在 uv.lock
uv run talkcut --help
uv run python tests/test_core.py && uv run python tests/test_nle.py   # 逻辑自测，不需要视频
bash tests/smoke.sh /tmp/talkcut-demo                                  # 从头跑通：转写 → 剪 → 草稿 → mp4 → XML → 读回
```

## 读回人改是怎么做的

人在软件里改的是「片段」，剪辑台管的是「句子」。`talkcut import` 读出对白轨上每个片段用的是原素材哪一截（FCP7 XML / OTIO / EDL 用 OpenTimelineIO，FCPXML 照 auto-editor 的写法自己读），落到逐字时间戳上，还原成剪辑台的时间线（段落 + 句子 + 句内删字 + 人拖过的剪点 + 人加的标记），再跟导出的那一版比，分成删段 / 挪顺序 / 改出入点 / 留白 / 标记五类。重算出来的剪点跟人那版逐帧核对；导出之后 AI 又改过几版的，人改会重放到最新版上。

## 组成（版本都锁定在 uv.lock）

| 部分 | 用的开源工程 | 版本 | 许可 |
|---|---|---|---|
| 中文转写 + 说话人 | FunASR（paraformer-zh / fsmn-vad / ct-punc / cam++） | 1.4.26，模型 v2.0.4 / v2.0.2 | MIT（模型见 ModelScope 页面） |
| 剪映草稿 | pyJianYingDraft | 0.3.1 | Apache-2.0 |
| 达芬奇 / PR / Final Cut 时间线 | OpenTimelineIO + otio-fcp-adapter + otio-cmx3600-adapter | 0.18.1 / 1.0.0 / 1.0.0 | Apache-2.0 |
| FCPXML 写法 | auto-editor（借写法，没搬代码） | f8678e3 | Unlicense |
| 剪辑规矩、看剪点画面 | browser-use/video-use（timeline_view.py 原样收录） | 43cfc566 | MIT |
| 视频处理 | ffmpeg（static-ffmpeg 下载） | 8.0 | static-ffmpeg MIT；ffmpeg 本身 LGPL/GPL |
| 扒参考片 | yt-dlp | 2026.10.26 | Unlicense |
| Python / 包管理 | CPython 3.11 + uv | 3.11.x / 0.13.8 | — |
| AI 剪辑师 | Claude Code（官方安装脚本） | 最新 | Anthropic 条款 |

完整清单和各自许可原文见 [THIRD_PARTY.md](THIRD_PARTY.md)。

## 目录

```
src/talkcut/      剪辑台程序（命令、时间线、操作、导出、读回 nle.py、渲染、转写、对齐、样片拆解）
skill/talkcut/    给 AI 的技能说明 + 各工具原始文档（reference/）
templates/        放进每个素材文件夹的 CLAUDE.md
install/          一键安装（Mac / Windows）
tests/            test_core.py、test_nle.py（逻辑自测）、smoke.sh（从头跑通）、sim_nle_edit.py（模拟人在软件里改）
.github/workflows 干净 Mac / Windows / Linux 虚拟机上的安装验证
```

样例素材：`tests/fixtures/样例访谈.mp4` 截自 极客湾Geekerwan《采访vivo & MediaTek研发大佬：蓝厂与天玑合作背后的故事》（CC BY 3.0，经 Wikimedia Commons）。`tests/fixtures/nle/premiere_example.xml` 来自 OpenTimelineIO 测试数据（Apache-2.0）。

## 已知边界

- Intel 芯片的老 Mac 不支持（torch 不出 Intel Mac 版本了）。
- 剪映：草稿只能写、不能读；最后导出 mp4 要在剪映里点（新版剪映不让程序导出）。
- 读回：只读对白轨和标记；调色、特效、字幕样式、别的轨上的空镜和音乐、多机位里人换的机位读不回来。达芬奇 / PR / Final Cut 真软件导出的文件，目前用照它们格式写的模拟文件和 PR 真实导出样例验过，真软件来回还没跑过。
- 多机位、4 人以上圆桌没用真素材验过。

## 许可证

AGPL-3.0-only，见 [LICENSE](LICENSE)。第三方组件见 [THIRD_PARTY.md](THIRD_PARTY.md)。
