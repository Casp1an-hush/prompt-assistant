#!/bin/bash
# 启用仓库内的版本化钩子目录（.githooks），换机器 clone 后跑一次即可。
# 用 core.hooksPath 而不是往 .git/hooks 里塞文件，钩子才能进版本库、可被审阅。

set -eu

ROOT=$(git rev-parse --show-toplevel)
cd "$ROOT"

if [ ! -d .githooks ]; then
  echo "✗ 当前目录没有 .githooks（请在仓库根目录运行本脚本）"
  exit 1
fi

chmod +x .githooks/*
git config core.hooksPath .githooks

echo "✓ 已启用钩子：git config core.hooksPath = $(git config core.hooksPath)"
echo "  提交后行为：CHANGELOG.md 有改动 → 自动同步桌面更新日志.docx"
echo "             只改代码没改 CHANGELOG.md → 打印提醒"
