#!/bin/bash
# Finder 启动时不一定加载终端的 PATH 和 Conda 配置。
export PATH="$HOME/.local/bin:$HOME/.lmstudio/bin:/opt/homebrew/bin:/usr/local/bin:/Applications/Docker.app/Contents/Resources/bin:$PATH"
export NO_PROXY="127.0.0.1,localhost,${NO_PROXY:-}"
export no_proxy="127.0.0.1,localhost,${no_proxy:-}"

fail() {
  printf '\n启动未完成。%s\n' "$1" >&2
  if [ -t 0 ]; then read -r -p "按回车关闭此窗口…"; fi
  exit 1
}

cd -- "$(dirname -- "$0")" || fail "无法定位项目目录。"
printf '正在准备本地 RAG 知识库…\n'
conda_bin="${CONDA_EXE:-$(command -v conda)}"
for base in "${conda_bin%/bin/conda}" "$HOME/miniconda3" "$HOME/miniforge3" "$HOME/anaconda3" /opt/anaconda3 /opt/homebrew/Caskroom/miniforge/base; do
  if [ -n "$base" ] && [ -f "$base/etc/profile.d/conda.sh" ]; then
    source "$base/etc/profile.d/conda.sh" || fail "无法加载 Conda。"
    break
  fi
done
conda activate localrag || fail "请确认已安装 Conda 和 localrag 环境。"
python -m scripts.run_memory_demo --open "$@" || fail "请查看上方提示，检查服务和端口。"
