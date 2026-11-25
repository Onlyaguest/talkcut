#!/bin/bash
# 从头跑一遍：建工程 → 转写分人 → 粗剪 → 自然语言常见修改 → 撤回 → 剪映草稿 → mp4 → XML → 读回人改
# 用法：bash tests/smoke.sh <空文件夹>      （Mac / Linux / Windows 的 Git Bash 都能跑）
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEMO="${1:?给一个空文件夹}"
TC="${TALKCUT:-talkcut}"
step() { printf "\n===== %s =====\n" "$*"; }

rm -rf "$DEMO"; mkdir -p "$DEMO"
cp "$HERE/fixtures/样例访谈.mp4" "$DEMO/"
cd "$DEMO"

step "doctor"
$TC doctor

step "建工程（单机位，原视频就是主音轨）"
$TC init 样例访谈.mp4 --name 样例访谈

step "转写 + 分说话人"
$TC transcribe --speakers 2 --hotwords "天玑 vivo 联发科"
$TC speaker S0 --name 主持 --camera A
$TC speaker S1 --name 嘉宾 --camera A
test -s 剪辑工程/稿子.md
N=$($TC status | sed -n 's/^素材：\([0-9]*\) 句.*/\1/p')
echo "句子数：$N"
[ "$N" -ge 8 ] || { echo "句子太少"; exit 1; }

step "加第二个机位（同一文件当 B 机位，验证切机位）"
$TC cameras add B 样例访谈.mp4
$TC speaker S1 --camera B

step "粗剪：整条放进来，去语气词"
$TC keep-all -m "先整条放进来"
$TC fillers -m "去掉嗯嗯啊啊"
$TC stutter --dry
$TC stutter -m "去口吃"
$TC speaker S0 --host
$TC status | tee status.txt
grep -q '^主持人占比（主持' status.txt && echo "  ✔ status 按段报主持人占比"

step "常见修改"
$TC delete S0002 -m "这句删掉"
$TC split S0005 --name 第二段 -m "从这里分一段"
$TC move 段2 --before 段1 -m "把第二段提前"
$TC cam S0006 A -m "这里切到主持机位"
$TC set min_shot=1.5 -m "别切那么碎"
cat > ops.json <<'EOF'
{"message": "一句话里的两处修改", "ops": [
  {"op": "delete", "refs": ["S0003"]},
  {"op": "rename", "section": "段1", "name": "提前的那段"}
]}
EOF
$TC apply ops.json
$TC status

step "撤回 / 重做 / 回到某版"
$TC undo
$TC redo
$TC checkout 2
$TC history

step "剪映包装（转场、滤镜、调节、标题、人名条、推镜头、配乐、淡入淡出、字幕样式）"
$TC speaker S0 --role 测试头衔
$TC fx-list 转场 叠化
$TC split S0010 --name 第二段 -m "分一段"
$TC transition 段间 叠化 -m "每段之间加转场"
$TC filter 暖食 --strength 50 -m "整体调暖一点"
$TC grade --saturation 0.08 -m "颜色浓一点"
$TC namecards -m "加人名条"
$TC title "样例标题" --at 段1 --style 章节 -m "加章节标题"
$TC zoom S0003 -m "这句慢慢推近"
$TC effect 暗角 S0004 -m "这句加暗角"
$TC bgm 样例访谈.mp4 --volume 0.1 -m "配乐（用样例自己的声音代替）"
$TC fade --in 1 --out 1.5 -m "开头淡入结尾淡出"
$TC beep S0003:0-1 -m "这两个字加哔声"
$TC subtitle-style --font 思源中宋 --border -m "字幕换字体"
$TC fx
$TC fx-remove 特效 -m "暗角不要了"
$TC undo

step "剪映草稿"
D=$(head -1 剪辑工程/输出/剪映草稿位置.txt | tr -d '\r')
echo "草稿：$D"
test -s "$D/draft_content.json" && test -s "$D/draft_info.json"
grep -q '"type": "filter"\|"type":"filter"' "$D/draft_content.json" && echo "  ✔ 草稿里有滤镜轨"
grep -q '叠化' "$D/draft_content.json" && echo "  ✔ 草稿里有转场"
grep -q '哔声' "$D/draft_content.json" && echo "  ✔ 草稿里有哔声轨"

step "mp4 预览 + XML + 字幕"
$TC render --subs
$TC xml
$TC srt
ls -la 剪辑工程/输出/
test -s 剪辑工程/输出/字幕.srt
ls 剪辑工程/输出/预览_第*版.mp4 >/dev/null
ls 剪辑工程/输出/达芬奇PR交付包_第*版/时间线.xml >/dev/null
ls 剪辑工程/输出/达芬奇PR交付包_第*版/时间线.fcpxml >/dev/null

step "读回：原样导回来应该 0 处改动、剪点 0 帧差（XML / FCPXML / OTIO）"
for f in 剪辑工程/输出/达芬奇PR交付包_第*版/时间线.{xml,fcpxml,otio}; do
  out=$($TC import "$f" --dry)
  echo "$out" | head -2
  echo "$out" | grep -q "人改了 0 处" && echo "$out" | grep -q "最多差 0 帧"
done

step "读回：模拟人在 PR 里删一段、加一个标记，导回来存一版、上锁，再想加回被拒"
PKG=$(ls -d 剪辑工程/输出/达芬奇PR交付包_第*版 | tail -1)
cat > 人改.json <<'EOF2'
[{"do": "delete", "src": [20.0, 24.0]}, {"do": "marker", "at_src": 40.0, "name": "这里插空镜"}]
EOF2
python -I "$HERE/sim_nle_edit.py" "$PKG/时间线.xml" 人改.json 人改后 --sentences 剪辑工程/sentences.json
$TC import 人改后/PR导出.xml
$TC locks
$TC import 人改后/FinalCut导出.fcpxml --dry | head -3
$TC import 人改后/达芬奇导出.edl --dry | head -3
blocked=$($TC keep-all 2>&1 || true)          # 被拒时退出码非 0，pipefail 下不能直接接 grep
if echo "$blocked" | grep -q "盖掉"; then echo "  ✔ 想把整条素材放回来（会加回人删的那段），被拒"; else echo "  ✘ 锁没拦住"; exit 1; fi

printf "\n✅ 从头跑通\n"
