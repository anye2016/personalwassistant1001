#!/usr/bin/env bash
# macOS 下双击本文件即可启动；目录内的 start.sh 负责安装依赖与启动服务。
cd "$(dirname "$0")" || exit 1
exec bash ./start.sh
