#!/bin/sh
# 把程式更新到 QNAP 上的 Docker，並重建、重啟容器。
# NAS 上的設定（config/）、資料（data/）、數字樣本（templates/）、.env 都不會被覆蓋。
# 部署完會自動刪掉這個專案的舊映像檔（<none>）和建置快取，NAS 空間不會越用越多。
# 花多久（2026-12-12 實測，清掉快取後）：一般部署約 40 秒（ffmpeg 等底層沿用正在跑的映像檔，只重裝 Python 套件）；
# 完全從頭建置（例如改了 Dockerfile 前段）約 5 分鐘。結尾會印出這次花了多久。
set -e
cd "$(dirname "$0")"
NAS_DIR=/share/Container/gas-meter
DOCKER_BIN=/share/CACHEDEV12_DATA/.qpkg/container-station/bin

START=$(date +%s)

COPYFILE_DISABLE=1 tar --no-xattrs -czf - --exclude=__pycache__ --exclude='*.pyc' \
  Dockerfile compose.yaml .dockerignore docker-entrypoint.sh pyproject.toml uv.lock .python-version \
  README.md config.toml gas_meter \
| ssh qnap-gas "cd $NAS_DIR && tar -xzf - && BUILD_TIME='$(date '+%Y-%m-%d %H:%M')' PATH=$DOCKER_BIN:\$PATH docker compose up -d --build 2>&1 | tail -3"

# 每次 build 都會產生新的 gas-meter:latest，舊的那個會變成 <none>（約 900 MB）留在 NAS 上。
# 只清這個專案的（compose 標籤 gas-meter），不會動到 NAS 上其他專案的映像檔。
# 建置快取（Build Cache）：一次建置會留下約 1～2 GB 的暫存層，只是為了讓下次建置快一點。
# 這個專案不常部署，所以建完就清。注意：快取是 NAS 上所有專案共用的，這行會一起清掉
# 其他專案的快取（不會掉任何資料，只會讓它們下次建置慢一點）。
ssh qnap-gas "PATH=$DOCKER_BIN:\$PATH docker image prune -f --filter label=com.docker.compose.project=gas-meter | tail -1; \
  PATH=$DOCKER_BIN:\$PATH docker builder prune -f | tail -1"
echo "這次部署花了 $(( $(date +%s) - START )) 秒"
echo "已更新。儀表板：http://192.168.51.230:8788  執行紀錄：http://192.168.51.230:8788/logs"
