# 第三方组件和许可

talkcut 自己的代码以仓库根目录的 LICENSE 为准。下面是它用到、收录或借鉴的第三方东西。

## 收录在仓库里的（原样带着许可原文）

| 组件 | 位置 | 许可 | 说明 |
|---|---|---|---|
| browser-use/video-use @43cfc566 | `src/talkcut/vendor_video_use/` | MIT（同目录 LICENSE） | `timeline_view.py` 原样收录；剪辑规矩写进了技能说明 |
| pyJianYingDraft 的 README 和 LICENSE | `skill/talkcut/reference/` | Apache-2.0 | 给 AI 查用法的原始文档；库本身安装时从 PyPI 下载 |
| 样例访谈 | `tests/fixtures/样例访谈.mp4` | CC BY 3.0 | 截自 极客湾Geekerwan《采访vivo & MediaTek研发大佬：蓝厂与天玑合作背后的故事》，经 Wikimedia Commons |
| PR 导出样例 | `tests/fixtures/nle/premiere_example.xml` | Apache-2.0 | OpenTimelineIO/otio-fcp-adapter 测试数据 |
| 剪映花字 / 字体名单 | `skill/talkcut/剪映花字与气泡.md` | — | 只列名字和来源，不含素材本身 |

## 安装时下载的（不在仓库里，版本锁在 uv.lock）

| 组件 | 许可 |
|---|---|
| pyJianYingDraft 0.3.1 | Apache-2.0 |
| FunASR 1.4.26 | MIT；模型（paraformer-zh、fsmn-vad、ct-punc、cam++）按各自 ModelScope 页面的许可 |
| modelscope 1.40.3 | Apache-2.0 |
| OpenTimelineIO 0.18.1、otio-fcp-adapter 1.0.0、otio-cmx3600-adapter 1.0.0 | Apache-2.0 |
| torch / torchaudio 2.9.1 | BSD-3-Clause |
| numpy、librosa（ISC）、matplotlib、pillow（MIT-CMU）、requests（Apache-2.0）、websockets（BSD-3-Clause） | 各自许可 |
| static-ffmpeg 3.0 | MIT；它下载的 ffmpeg 8.0 是 LGPL/GPL 构建，talkcut 只以命令行方式调用 |
| yt-dlp 2026.10.26 | Unlicense |
| uv 0.13.8 | Apache-2.0 / MIT |
| Claude Code | Anthropic 的使用条款；用你自己的账号 |

## 借鉴了写法、没有搬代码的

| 来源 | 许可 | 借了什么 |
|---|---|---|
| WyattBlue/auto-editor（f8678e3，`src/exports/fcp11.nim`、`src/imports/fcp11.nim`） | Unlicense | FCPXML 1.11 的结构：format + asset、spine 里的 asset-clip、标记挂在片段上用片段时间；读 FCPXML 时下挂片段的时间换算 |
| 访谈剪辑 SOP 里引用的开源剪辑工程 | 各条在 `skill/talkcut/访谈剪辑SOP.md` 里标了出处和许可 | 剪辑规矩（只借做法） |
