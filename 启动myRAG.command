#!/bin/bash
# macOS Finder 双击入口。只激活本项目的 localrag，不改用户的 Shell 配置。
set -u
umask 077
export PATH="$HOME/.docker/bin:$HOME/.lmstudio/bin:/opt/homebrew/bin:/usr/local/bin:/Applications/Docker.app/Contents/Resources/bin:${PATH:-/usr/bin:/bin}:/usr/sbin:/sbin"
export MINICONDA="${MINICONDA:-$HOME/miniconda3}"
export PYTHONNOUSERSITE=1 PYTHONUTF8=1
unset PYTHONHOME PYTHONPATH
ARG_COUNT=$#

myrag_launch_fail() {
  if [ -n "$1" ]; then printf '\n  ×  %s\n' "$1" >&2; fi
  if [ "$ARG_COUNT" -eq 0 ] && [ -t 0 ]; then
    read -r -p "  按回车键结束…" _
  fi
  exit 1
}

cd -P -- "$(dirname -- "$0")" || myrag_launch_fail "无法进入 myRAG 项目目录。"
[ -f "$MINICONDA/etc/profile.d/conda.sh" ] || myrag_launch_fail "请检查 Miniconda 安装位置或设置 MINICONDA。"
ENV_ROOT="$MINICONDA/envs/localrag"
[ -x "$ENV_ROOT/bin/python" ] || myrag_launch_fail "未找到 localrag。请先按 README 准备 Python 3.11 环境。"

set +u
source "$MINICONDA/etc/profile.d/conda.sh" && conda activate "$ENV_ROOT" || myrag_launch_fail "无法激活 localrag。"
set -u
export HF_HOME="$ENV_ROOT/var/cache/huggingface" TORCH_HOME="$ENV_ROOT/var/cache/torch"
"$ENV_ROOT/bin/python" -B -m scripts.launch_local "$@"
status=$?
if [ "$status" -ne 0 ] && [ "$status" -ne 130 ]; then myrag_launch_fail ""; fi
exit "$status"
