#!/bin/sh
# 把程式更新到 QNAP 上的 Docker，並重建、重啟容器（大約 1 分鐘）。
# NAS 上的設定（config/）、資料（data/）、數字樣本（templates/）、.env 都不會被覆蓋。
set -e
cd "$(dirname "$0")"
NAS_DIR=/share/Container/gas-meter
DOCKER_BIN=/share/CACHEDEV12_DATA/.qpkg/container-station/bin

COPYFILE_DISABLE=1 tar --no-xattrs -czf - --exclude=__pycache__ --exclude='*.pyc' \
  Dockerfile compose.yaml .dockerignore docker-entrypoint.sh pyproject.toml uv.lock .python-version \
  README.md config.toml gas_meter \
| ssh qnap-gas "cd $NAS_DIR && tar -xzf - && BUILD_TIME='$(date '+%Y-%m-%d %H:%M')' PATH=$DOCKER_BIN:\$PATH docker compose up -d --build 2>&1 | tail -3"
echo "已更新。儀表板：http://192.168.51.230:8788  執行紀錄：http://192.168.51.230:8788/logs"
