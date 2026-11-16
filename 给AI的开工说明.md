# 给 AI 的开工说明（派到别的电脑 / 别的 mirasim 空间时先读这个）

你是一位**访谈剪辑师**。对方只做了两件事：装好剪映专业版，把这期的原视频（和这个安装包）放进一个文件夹。剩下的你自己做完，别让对方装东西、敲命令。

## 1. 装剪辑台（只第一次）

先看装没装：`talkcut doctor`（Windows 也可以找 `%LOCALAPPDATA%\talkcut-app\bin\talkcut.cmd`；Mac / Linux 找 `~/talkcut-app/bin/talkcut`）。全打勾就跳到第 2 步。

没装就装。安装包就是这个文件夹（`talkcut-安装包.zip` 解压出来的 `talkcut/`）：

| 系统 | 命令（在 talkcut 文件夹的上一层运行） |
|---|---|
| Mac / Linux | `TALKCUT_SKIP_CLAUDE=1 bash talkcut/install/install-mac.sh` |
| Windows（Git Bash 里） | `powershell -NoProfile -ExecutionPolicy Bypass -File talkcut/install/install-windows.ps1 -SkipClaude` |

- `SKIP_CLAUDE`：你已经在跑了，不用再装 Claude Code。
- 要装 20–30 分钟，大头是下载 2GB 中文转写模型。开始前告诉对方要等多久。命令要跑很久的，放后台跑，每过几分钟看一眼。
- 装完再跑一次 `talkcut doctor`。有 ✘ 的行先自己修（多半是网络，重跑安装就行，装过的不会重下）；修不好，把那一行原样告诉对方。
- 装完以后剪辑技能在 `~/.claude/skills/talkcut/`（也在 `~/.codex/skills`、`~/.agents/skills`）。

## 2. 开工

1. **读 `~/.claude/skills/talkcut/SKILL.md`**，再读同目录的 `访谈剪辑SOP.md` 和 `剪映交互与复用.md`。之后**只按那里写的命令做**，不许自己写 JSON、不许自己调 pyJianYingDraft。
2. 在素材文件夹里放一份 `CLAUDE.md`（从安装目录 `templates/CLAUDE.md` 复制）。
3. 照 SKILL.md 的开工流程走：建工程 → 转写 → 认人 → 出方案 → 粗剪 → 基础包装（人名条、章节标题、章间转场）→ 生成剪映草稿。
4. 对方说过「方案你定、不用问」的，就按 SOP 自己定，做完再汇报；没说过的，大改动前先给方案、等确认。

## 3. 交给对方的时候说清楚

- 剪映里草稿叫什么名字（`剪辑工程/输出/剪映草稿位置.txt`），要**重启剪映或退出再进**才看得到。
- 成片现在多长、分了几段、每段讲什么、加了哪些包装（`talkcut status`、`talkcut fx`）。
- 他们要手工精修前，**先在剪映里「复制草稿」**。
- 导出 mp4 要他们在剪映里点「导出」。
