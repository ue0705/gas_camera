#!/bin/sh
# 把程式更新到 QNAP 上的 Docker，並重建、重啟容器。
# NAS 上的設定（config/）、資料（data/）、數字樣本（templates/）、.env 都不會被覆蓋。
# 建置失敗會重試；確認儀表板版本與本機相同後才算部署成功。
# 部署成功後會自動刪掉這個專案的舊映像檔（<none>）和建置快取，NAS 空間不會越用越多。
# 花多久（2026-12-12 實測，清掉快取後）：一般部署約 40 秒（ffmpeg 等底層沿用正在跑的映像檔，只重裝 Python 套件）；
# 完全從頭建置（例如改了 Dockerfile 前段）約 5 分鐘。結尾會印出這次花了多久。
#
# 測試時可用環境變數覆寫（預設維持正式環境）：
#   DEPLOY_SSH_HOST、DEPLOY_API_URL、DEPLOY_RETRY_WAIT、DEPLOY_MAX_ATTEMPTS、
#   DEPLOY_HEALTH_TIMEOUT、DEPLOY_HEALTH_INTERVAL
set -e
cd "$(dirname "$0")"
NAS_DIR=/share/Container/gas-meter
DOCKER_BIN=/share/CACHEDEV12_DATA/.qpkg/container-station/bin
SSH_HOST=${DEPLOY_SSH_HOST:-qnap-gas}
API_URL=${DEPLOY_API_URL:-http://192.168.51.230:8788/api/data}
RETRY_WAIT=${DEPLOY_RETRY_WAIT:-15}
MAX_ATTEMPTS=${DEPLOY_MAX_ATTEMPTS:-3}
HEALTH_TIMEOUT=${DEPLOY_HEALTH_TIMEOUT:-90}
HEALTH_INTERVAL=${DEPLOY_HEALTH_INTERVAL:-2}
DASHBOARD_URL=$(printf '%s' "$API_URL" | sed 's|/api/data/*$||')
LOGS_URL="$DASHBOARD_URL/logs"

START=$(date +%s)
BUILD_TIME=$(date '+%Y-%m-%d %H:%M')

run_py() {
  if command -v python3 >/dev/null 2>&1; then
    python3 "$@"
  else
    uv run python "$@"
  fi
}

LOCAL_VERSION=$(run_py -c '
import pathlib, re, sys
text = pathlib.Path("gas_meter/__init__.py").read_text(encoding="utf-8")
m = re.search(r"^__version__\s*=\s*[\"'\'']([^\"'\'']+)[\"'\'']", text, re.M)
if not m:
    sys.stderr.write("讀不到 gas_meter/__init__.py 的 __version__\n")
    sys.exit(1)
print(m.group(1))
')

# 先傳檔。失敗就停，不要重建容器。
set +e
COPYFILE_DISABLE=1 tar --no-xattrs -czf - --exclude=__pycache__ --exclude='*.pyc' \
  Dockerfile compose.yaml .dockerignore docker-entrypoint.sh pyproject.toml uv.lock .python-version \
  README.md config.toml gas_meter \
| ssh "$SSH_HOST" "cd $NAS_DIR && tar -xzf -"
upload_rc=$?
set -e
if [ "$upload_rc" -ne 0 ]; then
  echo "部署失敗：無法把程式傳到 NAS"
  exit "$upload_rc"
fi

# 遠端用 POSIX sh：不要把 docker compose 接到 tail，否則結束代碼會變成 tail 的。
# 成功印最後 3 行，失敗印最後 30 行，再把 compose 的結束代碼傳回來。
compose_once() {
  ssh "$SSH_HOST" "cd $NAS_DIR && out=\$(BUILD_TIME='$BUILD_TIME' PATH=$DOCKER_BIN:\$PATH docker compose up -d --build 2>&1); rc=\$?; if [ \$rc -eq 0 ]; then printf '%s\n' \"\$out\" | tail -3; else printf '%s\n' \"\$out\" | tail -30; fi; exit \$rc"
}

attempt=1
compose_ok=0
last_rc=1
while [ "$attempt" -le "$MAX_ATTEMPTS" ]; do
  if [ "$attempt" -gt 1 ]; then
    echo "建置失敗（第 $((attempt - 1))/${MAX_ATTEMPTS} 次），${RETRY_WAIT} 秒後重試"
    sleep "$RETRY_WAIT"
  fi
  set +e
  compose_once
  last_rc=$?
  set -e
  if [ "$last_rc" -eq 0 ]; then
    compose_ok=1
    break
  fi
  attempt=$((attempt + 1))
done

if [ "$compose_ok" -ne 1 ]; then
  echo "部署失敗，NAS 仍在跑舊版"
  exit "$last_rc"
fi

# 建置成功後最多等 HEALTH_TIMEOUT 秒，確認儀表板版本與本機相同。
deadline=$(( $(date +%s) + HEALTH_TIMEOUT ))
got=""
matched=0
while :; do
  json=$(curl -sS --max-time 5 "$API_URL" 2>/dev/null || true)
  if [ -n "$json" ]; then
    parsed=$(printf '%s' "$json" | run_py -c '
import json, sys
try:
    data = json.load(sys.stdin)
    version = data.get("version", "")
    print(version if isinstance(version, str) else "")
except Exception:
    print("")
' 2>/dev/null || true)
    if [ -n "$parsed" ]; then
      got=$parsed
      if [ "$got" = "$LOCAL_VERSION" ]; then
        matched=1
        break
      fi
    fi
  fi
  now=$(date +%s)
  if [ "$now" -ge "$deadline" ]; then
    break
  fi
  sleep "$HEALTH_INTERVAL"
done

if [ "$matched" -ne 1 ]; then
  if [ -n "$got" ]; then
    echo "部署失敗：儀表板版本是 ${got}，本機是 ${LOCAL_VERSION}"
  else
    echo "部署失敗：${HEALTH_TIMEOUT} 秒內無法確認儀表板版本（本機 ${LOCAL_VERSION}）"
  fi
  exit 1
fi

# 每次 build 都會產生新的 gas-meter:latest，舊的那個會變成 <none>（約 900 MB）留在 NAS 上。
# 只清這個專案的（compose 標籤 gas-meter），不會動到 NAS 上其他專案的映像檔。
# 建置快取（Build Cache）：一次建置會留下約 1～2 GB 的暫存層，只是為了讓下次建置快一點。
# 這個專案不常部署，所以建完就清。注意：快取是 NAS 上所有專案共用的，這行會一起清掉
# 其他專案的快取（不會掉任何資料，只會讓它們下次建置慢一點）。
ssh "$SSH_HOST" "PATH=$DOCKER_BIN:\$PATH docker image prune -f --filter label=com.docker.compose.project=gas-meter | tail -1; \
  PATH=$DOCKER_BIN:\$PATH docker builder prune -f | tail -1"
echo "這次部署花了 $(( $(date +%s) - START )) 秒"
echo "已更新 ${LOCAL_VERSION}。儀表板：${DASHBOARD_URL}  執行紀錄：${LOGS_URL}"
