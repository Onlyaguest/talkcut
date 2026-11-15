#!/bin/bash
# 双击运行（如果提示无法验证开发者：右键这个文件 → 打开）
bash "$(dirname "$0")/install-mac.sh"
echo
read -n 1 -s -r -p "按任意键关闭窗口"
