#!/bin/bash
# 公开前体检：在整个 git 历史（每个提交的每个文件 + 提交说明 + 作者）里搜敏感词，搜到就列出来并返回 1。
# 用法：bash tools/audit_public.sh 敏感词.txt [仓库目录]
#   敏感词.txt 一行一个（客户称呼、价格、内部路径、密钥前缀……），# 开头是注释。
#   词表本身别放进仓库：放进来就等于把要藏的词公开了。
set -uo pipefail
WORDS="${1:?给一个敏感词表文件}"
REPO="${2:-.}"
cd "$REPO" || exit 2
hit=0
while IFS= read -r w || [ -n "$w" ]; do
  [ -z "$w" ] && continue
  case "$w" in \#*) continue;; esac
  n_blob=$(git log --all -p --format= | grep -cF -- "$w")
  n_msg=$(git log --all --format='%an %ae %cn %ce %B' | grep -cF -- "$w")
  n_path=$(git log --all --name-only --format= | grep -cF -- "$w")
  if [ "$n_blob" -gt 0 ] || [ "$n_msg" -gt 0 ] || [ "$n_path" -gt 0 ]; then
    echo "✘ 「$w」：文件内容 $n_blob 行，提交说明/作者 $n_msg 行，文件名 $n_path 个"
    hit=1
  fi
done < "$WORDS"
# 大文件（素材、安装包）
big=$(git rev-list --objects --all | git cat-file --batch-check='%(objecttype) %(objectsize) %(rest)' | awk '$1=="blob" && $2>3000000 {print $2, $3}')
[ -n "$big" ] && { echo "✘ 超过 3MB 的文件："; echo "$big"; hit=1; }
if [ $hit = 0 ]; then echo "✔ 全部历史（$(git rev-list --all | wc -l) 个提交）里搜不到词表里的 $(grep -cv '^\s*\(#\|$\)' "$WORDS") 个词，也没有超过 3MB 的文件"; fi
exit $hit
