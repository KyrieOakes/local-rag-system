#!/bin/bash
# 独立的演示集合与端口。原有会议库可以同时运行。
cd -- "$(dirname -- "$0")" || exit 1
exec ./启动RAG.command --workspace "$@"
