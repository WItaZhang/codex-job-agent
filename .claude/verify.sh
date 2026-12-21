#!/bin/bash
# 本项目的"完成标准"：和 CLAUDE.md「验证」一节的命令一致。
set -e
cd "$(dirname "$0")/.."
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
"$UV" sync --locked
"$UV" run ruff check src tests
"$UV" run ruff format --check src tests
"$UV" run python -m pytest -q -p no:cacheprovider
