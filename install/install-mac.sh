#!/bin/bash
# AI 剪辑台 · Mac 一键安装（Linux 也能用）
# 用法：打开「终端」，把这个文件拖进去，回车。或者：bash ~/Downloads/talkcut/install/install-mac.sh
# 不需要管理员密码；所有东西装在 ~/talkcut-app 一个文件夹里，删掉这个文件夹就卸载干净。
set -euo pipefail

UV_VERSION="0.13.8"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP="${TALKCUT_HOME:-$HOME/talkcut-app}"
BIN="$HOME/.local/bin"

say()  { printf "\n\033[1;34m▶ %s\033[0m\n" "$*"; }
ok()   { printf "\033[1;32m  ✔ %s\033[0m\n" "$*"; }
fail() { printf "\n\033[1;31m✘ %s\033[0m\n\n把这个窗口截图发给帮你装的人。\n" "$*"; exit 1; }
trap 'fail "第 $LINENO 行出错了"' ERR

# 梯子：很多梯子只开了「系统代理」，终端里的程序看不到。这里读出系统代理，让下载也走梯子
use_system_proxy() {
  [ -n "${HTTPS_PROXY:-}${https_proxy:-}${ALL_PROXY:-}" ] && return 0
  command -v scutil >/dev/null 2>&1 || return 0
  local p host port
  p="$(scutil --proxy 2>/dev/null)" || return 0
  if echo "$p" | grep -q "HTTPSEnable : 1"; then
    host=$(echo "$p" | awk '/HTTPSProxy :/{print $3}'); port=$(echo "$p" | awk '/HTTPSPort :/{print $3}')
  elif echo "$p" | grep -q "HTTPEnable : 1"; then
    host=$(echo "$p" | awk '/HTTPProxy :/{print $3}'); port=$(echo "$p" | awk '/HTTPPort :/{print $3}')
  fi
  if [ -n "${host:-}" ] && [ -n "${port:-}" ]; then
    export HTTPS_PROXY="http://$host:$port" HTTP_PROXY="http://$host:$port"
    export NO_PROXY="localhost,127.0.0.1,modelscope.cn,.modelscope.cn,.aliyuncs.com"
    echo "  · 用系统代理（梯子）：$host:$port"
  fi
}

echo "=============================================="
echo "   AI 剪辑台 安装程序（大约 10–30 分钟，看网速）"
echo "   安装位置：$APP"
echo "=============================================="

case "$(uname -s)-$(uname -m)" in
  Darwin-arm64|Linux-x86_64|Linux-aarch64) ;;
  Darwin-x86_64) fail "这台是 Intel 芯片的老款 Mac，转写用的 torch 已经不出 Intel Mac 版了。请换 M 芯片的 Mac 或 Windows 电脑" ;;
  *) fail "不支持这台电脑：$(uname -s) $(uname -m)" ;;
esac
use_system_proxy
FREE_GB=$(df -Pk "$HOME" | awk 'NR==2{print int($4/1024/1024)}')
[ "$FREE_GB" -ge 8 ] || fail "硬盘剩余空间只有 ${FREE_GB}GB，至少要 8GB（素材另算）"

say "1/7 复制程序文件"
mkdir -p "$APP" "$BIN"
if [ "$SRC" != "$APP" ]; then
  # 只复制程序本身，不动已经下载好的模型和 Python
  for item in pyproject.toml uv.lock .python-version README.md 给AI的开工说明.md src skill templates install docs; do
    [ -e "$SRC/$item" ] && rm -rf "$APP/$item" && cp -R "$SRC/$item" "$APP/$item"
  done
fi
ok "程序在 $APP"

export UV_INSTALL_DIR="$APP/bin" UV_NO_MODIFY_PATH=1
export UV_PYTHON_INSTALL_DIR="$APP/python" UV_CACHE_DIR="$APP/cache/uv" UV_PYTHON_PREFERENCE=only-managed
export MODELSCOPE_CACHE="$APP/models" TALKCUT_HOME="$APP"

say "2/7 安装 uv（Python 环境管理工具 ${UV_VERSION}）"
if [ ! -x "$APP/bin/uv" ] || [ "$("$APP/bin/uv" --version | awk '{print $2}')" != "$UV_VERSION" ]; then
  curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" | sh >/dev/null || fail "下载 uv 失败：检查网络（需要能上 github.com）"
fi
ok "$("$APP/bin/uv" --version)"

say "3/7 安装 Python 3.11 和剪辑用的库（按锁定版本，约 1.5GB）"
if [ "$(uname -s)" = "Darwin" ] && ! xcode-select -p >/dev/null 2>&1; then
  export CC=false   # 没装 Xcode 命令行工具时别弹窗；个别库会自动退回纯 Python 版
fi
( cd "$APP" && "$APP/bin/uv" sync --frozen --no-dev ) || fail "安装 Python 库失败：多半是网络问题，重新运行一次安装试试"
ok "Python 库装好了"

say "4/7 准备 ffmpeg（视频处理，固定用 8.0 版）"
"$APP/.venv/bin/python" -c "from talkcut.media import ffmpeg_bin; print('  ', ffmpeg_bin()[0])" || fail "下载 ffmpeg 失败：检查网络（需要能上 github.com）"
ok "ffmpeg 准备好了"

# talkcut 命令（固定用安装目录里的环境和模型）
cat > "$APP/bin/talkcut" <<EOF
#!/bin/bash
export MODELSCOPE_CACHE="$APP/models" TALKCUT_HOME="$APP"
exec "$APP/.venv/bin/talkcut" "\$@"
EOF
chmod +x "$APP/bin/talkcut"
ln -sf "$APP/bin/talkcut" "$BIN/talkcut"

say "5/7 下载中文转写模型（FunASR，约 2GB，只下一次）"
if [ "${TALKCUT_SKIP_MODELS:-0}" = "1" ]; then
  echo "  （跳过：TALKCUT_SKIP_MODELS=1）"
else
  "$APP/bin/talkcut" models || fail "模型下载失败：检查网络后重新运行安装"
fi

say "6/7 安装 Claude Code（AI 剪辑师本体）"
if command -v claude >/dev/null || [ -x "$BIN/claude" ]; then
  ok "已经装过：$( (command -v claude || echo "$BIN/claude") | head -1)"
elif [ "${TALKCUT_SKIP_CLAUDE:-0}" = "1" ]; then
  echo "  （跳过：TALKCUT_SKIP_CLAUDE=1）"
else
  curl -fsSL https://claude.ai/install.sh | bash || fail "Claude Code 安装失败：检查梯子是否开着"
  ok "Claude Code 装好了"
fi

say "7/7 登记剪辑技能、放桌面入口"
SKILL_TEXT="$(sed "s#{{TALKCUT}}#$APP/bin/talkcut#g; s#{{APP}}#$APP#g" "$APP/skill/talkcut/SKILL.md")"
for d in "$HOME/.claude/skills" "$HOME/.codex/skills" "$HOME/.agents/skills"; do
  case "$d" in */.claude/*) ;; *) [ -d "$(dirname "$d")" ] || continue ;; esac
  rm -rf "$d/talkcut"; mkdir -p "$d/talkcut"
  cp -R "$APP/skill/talkcut/." "$d/talkcut/"
  printf "%s\n" "$SKILL_TEXT" > "$d/talkcut/SKILL.md"
  ok "技能已登记：$d/talkcut"
done

LAUNCH="$APP/bin/AI剪辑台.command"
cat > "$LAUNCH" <<EOF
#!/bin/bash
# 双击：选素材文件夹 → 在那里启动 AI 剪辑师
export PATH="$BIN:$APP/bin:\$PATH" MODELSCOPE_CACHE="$APP/models" TALKCUT_HOME="$APP"
if [ -z "\${HTTPS_PROXY:-}" ] && command -v scutil >/dev/null; then
  P="\$(scutil --proxy)"
  if echo "\$P" | grep -q "HTTPSEnable : 1"; then
    export HTTPS_PROXY="http://\$(echo "\$P" | awk '/HTTPSProxy :/{print \$3}'):\$(echo "\$P" | awk '/HTTPSPort :/{print \$3}')"
    export NO_PROXY="localhost,127.0.0.1,modelscope.cn,.modelscope.cn,.aliyuncs.com"
  fi
fi
if [ "\$(uname -s)" = "Darwin" ]; then
  DIR=\$(osascript -e 'POSIX path of (choose folder with prompt "选一个放这期素材的文件夹")' 2>/dev/null) || exit 0
else
  DIR="\${1:-\$PWD}"
fi
cd "\$DIR" || exit 1
[ -f CLAUDE.md ] || cp "$APP/templates/CLAUDE.md" CLAUDE.md
clear
echo "AI 剪辑台 · 素材文件夹：\$DIR"
echo "直接打字说要求就行，比如：帮我把这期粗剪到 18 分钟。说「退出」或按两次 Ctrl+C 关闭。"
echo
exec claude "我在剪这个文件夹里的访谈。先看看情况，告诉我现在到哪一步了。"
EOF
chmod +x "$LAUNCH"
if [ -d "$HOME/Desktop" ]; then
  cp "$LAUNCH" "$HOME/Desktop/AI剪辑台.command" && chmod +x "$HOME/Desktop/AI剪辑台.command"
  ok "桌面上放了「AI剪辑台」，以后双击它就能开始"
fi

# 让终端找得到 talkcut 和 claude
for rc in "$HOME/.zshrc" "$HOME/.bashrc"; do
  [ -f "$rc" ] || [ "$rc" = "$HOME/.zshrc" ] || continue
  grep -q 'talkcut-app PATH' "$rc" 2>/dev/null || printf '\nexport PATH="$HOME/.local/bin:$PATH"  # talkcut-app PATH\n' >> "$rc"
done

say "最后检查"
"$APP/bin/talkcut" doctor || { [ "${TALKCUT_SKIP_MODELS:-0}" = "1" ] && echo "（跳过了模型，模型一项打 ✘ 是正常的）" || fail "检查没通过"; }

trap - ERR
echo
echo "=============================================="
echo "  ✅ 安装完成！"
echo "  以后：双击桌面上的「AI剪辑台」，选素材文件夹，直接说要求。"
echo "  第一次打开会让你登录 Claude 账号（浏览器里点同意就行）。"
echo "=============================================="
