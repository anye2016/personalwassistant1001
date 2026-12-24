#!/usr/bin/env bash
# 启动本机工作助手（macOS / Linux）。首次运行会自动创建虚拟环境并安装依赖。
set -u
cd "$(dirname "$0")" || exit 1

pause() {
  if [ -t 0 ]; then
    read -r -p "按回车键退出..." _ || true
  fi
}

PY=""
for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
      PY="$candidate"
      break
    fi
  fi
done

if [ -z "$PY" ]; then
  echo "没有找到 Python 3.10 或更新版本。"
  echo "请先安装 Python 3.10+：https://www.python.org/downloads/"
  pause
  exit 1
fi

if [ -f ".venv/bin/python" ]; then
  if ! ./.venv/bin/python -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
    echo "现有 .venv 的 Python 版本过低，正在重建运行环境..."
    rm -rf .venv
  fi
fi

if [ ! -d ".venv" ]; then
  echo "首次启动，正在创建运行环境（只需一次）..."
  if ! "$PY" -m venv .venv; then
    echo "创建虚拟环境失败。请确认已安装 python3-venv（Debian/Ubuntu：sudo apt install python3-venv）。"
    pause
    exit 1
  fi
fi

if [ ! -f ".venv/installed" ] || [ "requirements.txt" -nt ".venv/installed" ]; then
  echo "正在安装依赖（首次需要联网，通常 1–3 分钟）..."
  START_TS=$(date +%s)
  ./.venv/bin/python -m pip install --disable-pip-version-check --upgrade pip
  if ! ./.venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt; then
    echo ""
    echo "依赖安装失败。请检查网络后重试；如在国内网络，可先执行："
    echo "  ./.venv/bin/python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple"
    pause
    exit 1
  fi
  touch .venv/installed
  END_TS=$(date +%s)
  echo "依赖安装完成，用时 $((END_TS - START_TS)) 秒。"
fi

echo "正在启动服务，浏览器会自动打开 http://localhost:8787"
echo "停止服务：在本窗口按 Ctrl+C，或直接关闭窗口。"
./.venv/bin/python run.py
STATUS=$?
if [ "$STATUS" -ne 0 ] && [ "$STATUS" -ne 130 ] && [ "$STATUS" -ne 143 ]; then
  echo "服务异常退出（退出码 $STATUS）。可查看上方错误信息，或参考 docs/故障排查.md。"
  pause
fi
exit "$STATUS"
