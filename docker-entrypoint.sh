#!/bin/sh
set -e
# 第一次啟動時，設定資料夾裡還沒有 config.toml，就放一份預設的進去
if [ ! -f "$GAS_CONFIG" ]; then
  mkdir -p "$(dirname "$GAS_CONFIG")"
  cp /app/config.default.toml "$GAS_CONFIG"
  echo "已建立預設設定檔 $GAS_CONFIG"
fi
mkdir -p /app/data /app/templates
exec "$@"
