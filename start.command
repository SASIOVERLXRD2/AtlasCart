#!/bin/bash
set -euo pipefail

# 从 Finder 双击或任意工作目录执行，都定位到脚本所在仓库。
cd -- "$(dirname -- "$0")"
if [[ -z "${PYTHON:-}" ]]; then
  PYTHON=python3
  if [[ -x .venv/bin/python ]]; then PYTHON="$PWD/.venv/bin/python"; fi
fi

backend_pid=""
frontend_pid=""
cleanup() {
  trap - EXIT INT TERM
  for pid in "$backend_pid" "$frontend_pid"; do
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
    fi
  done
  for pid in "$backend_pid" "$frontend_pid"; do
    if [[ -n "$pid" ]]; then wait "$pid" 2>/dev/null || true; fi
  done
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

"$PYTHON" - <<'PY'
import importlib
import sys

if sys.version_info < (3, 9):
    raise SystemExit("需要 Python 3.9 或更新版本。")
for name in ("fastapi", "uvicorn", "pydantic"):
    try:
        importlib.import_module(name)
    except ImportError:
        raise SystemExit("缺少依赖，请用当前 Python 执行：python -m pip install -r requirements.txt")
PY

mkdir -p .logs
expected_backend_build=$("$PYTHON" -c 'from backend.app import BUILD_ID; print(BUILD_ID)')

port_open() {
  "$PYTHON" - "$1" <<'PY'
import socket
import sys
with socket.socket() as sock:
    sock.settimeout(0.3)
    raise SystemExit(0 if sock.connect_ex(("127.0.0.1", int(sys.argv[1]))) == 0 else 1)
PY
}

backend_ready=false
backend_build_current=false
frontend_ready=false
frontend_assets_current=false
if backend_body=$(curl --noproxy '*' --silent --fail --max-time 1 http://127.0.0.1:8188/api/v1/health 2>/dev/null); then
  if [[ "$backend_body" == *'"service":"commerce-api"'* ]]; then
    backend_ready=true
    if [[ "$backend_body" == *"\"build\":\"$expected_backend_build\""* ]]; then backend_build_current=true; fi
  fi
fi
if frontend_body=$(curl --noproxy '*' --silent --fail --max-time 1 http://127.0.0.1:5166/ 2>/dev/null); then
  if [[ "$frontend_body" == *'AtlasCart'* ]]; then frontend_ready=true; fi
fi
if [[ "$frontend_ready" == true ]] && frontend_assets=$(curl --noproxy '*' --silent --fail --max-time 1 http://127.0.0.1:5166/app.js 2>/dev/null); then
  if [[ "$frontend_assets" == *'data-cart-inc'* && "$frontend_assets" == *'attachAgentFeedback'* && "$frontend_assets" == *'agent-metrics'* ]]; then
    frontend_assets_current=true
  fi
fi

# 已有的是本项目旧版前端时自动重启，避免复用旧进程继续提供旧资源。
if [[ "$frontend_ready" == true && "$frontend_assets_current" != true ]]; then
  existing_frontend_pid=$(lsof -t -iTCP:5166 -sTCP:LISTEN 2>/dev/null | head -n 1 || true)
  existing_frontend_command=""
  if [[ -n "$existing_frontend_pid" ]]; then
    existing_frontend_command=$(ps -p "$existing_frontend_pid" -o command= 2>/dev/null || true)
  fi
  if [[ "$existing_frontend_command" == *"$PWD/frontend/serve.py"* ]]; then
    kill "$existing_frontend_pid" 2>/dev/null || true
    for ((wait_attempt=0; wait_attempt<20; wait_attempt++)); do
      if ! port_open 5166; then break; fi
      sleep 0.1
    done
    frontend_ready=false
  fi
fi

# 已有的是本项目旧版后端时自动重启，避免沿用旧接口和旧数据库进程。
if [[ "$backend_ready" == true && "$backend_build_current" != true ]]; then
  existing_backend_pid=$(lsof -t -iTCP:8188 -sTCP:LISTEN 2>/dev/null | head -n 1 || true)
  existing_backend_command=""
  if [[ -n "$existing_backend_pid" ]]; then
    existing_backend_command=$(ps -p "$existing_backend_pid" -o command= 2>/dev/null || true)
  fi
  if [[ "$existing_backend_command" == *"uvicorn backend.app:app"* ]]; then
    kill "$existing_backend_pid" 2>/dev/null || true
    for ((wait_attempt=0; wait_attempt<20; wait_attempt++)); do
      if ! port_open 8188; then break; fi
      sleep 0.1
    done
    backend_ready=false
  fi
fi

if [[ "$backend_ready" != true ]] && port_open 8188; then
  echo "端口 8188 已被其他服务占用，未检测到 AtlasCart 后端。" >&2
  exit 1
fi
if [[ "$frontend_ready" != true ]] && port_open 5166; then
  echo "端口 5166 已被其他服务占用，未检测到 AtlasCart 前端。" >&2
  exit 1
fi

if [[ "$backend_ready" != true ]]; then
  "$PYTHON" -m uvicorn backend.app:app --host 127.0.0.1 --port 8188 >.logs/backend.log 2>&1 &
  backend_pid=$!
fi
if [[ "$frontend_ready" != true ]]; then
  "$PYTHON" -u frontend/serve.py >.logs/frontend.log 2>&1 &
  frontend_pid=$!
fi

# 绕过本机代理，检测实际 HTTP 服务而非仅检测进程存在。
ready=false
for ((attempt=0; attempt<100; attempt++)); do
  if [[ -n "$backend_pid" ]] && ! kill -0 "$backend_pid" 2>/dev/null; then
    break
  fi
  if [[ -n "$frontend_pid" ]] && ! kill -0 "$frontend_pid" 2>/dev/null; then
    break
  fi
  if curl --noproxy '*' --silent --fail --max-time 1 http://127.0.0.1:8188/api/v1/health >/dev/null &&
     curl --noproxy '*' --silent --fail --max-time 1 http://127.0.0.1:5166/ >/dev/null; then
    ready=true
    break
  fi
  sleep 0.2
done
if [[ "$ready" != true ]]; then
  echo "启动失败，服务日志如下：" >&2
  tail -n 20 .logs/backend.log .logs/frontend.log >&2
  exit 1
fi

# 双击 .command 时直接打开默认浏览器；自动化测试可设置 ATLAS_SKIP_BROWSER=1。
if [[ "${ATLAS_SKIP_BROWSER:-0}" != "1" ]]; then
  browser_url="http://localhost:5166/?v=$(date +%s)"
  if command -v open >/dev/null 2>&1; then
    open "$browser_url" >/dev/null 2>&1 || echo "浏览器打开失败，请手动访问 http://localhost:5166" >&2
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$browser_url" >/dev/null 2>&1 || echo "浏览器打开失败，请手动访问 http://localhost:5166" >&2
  fi
fi

if [[ "$backend_ready" == true || "$frontend_ready" == true ]]; then
  echo "已检测到 AtlasCart 服务，复用现有进程"
else
  echo "前后端已启动"
fi
echo "前端：http://localhost:5166"
echo "后端：http://localhost:8188/docs"
echo "日志：$PWD/.logs/"
echo "按 Ctrl+C 同时停止前后端。请保持此终端窗口打开。"

if [[ -z "$backend_pid" && -z "$frontend_pid" ]]; then
  exit 0
fi
while { [[ -z "$backend_pid" ]] || kill -0 "$backend_pid" 2>/dev/null; } &&
      { [[ -z "$frontend_pid" ]] || kill -0 "$frontend_pid" 2>/dev/null; }; do
  sleep 1
done
echo "服务意外退出，正在停止另一服务。请查看 .logs/ 中的日志。" >&2
exit 1
