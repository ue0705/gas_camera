"""瓦斯表小幫手：截圖 → 數字樣本比對（OpenCV）＋本機 Tesseract 交叉檢查 → 檢查 → 記錄 → Discord 回報 + 欣泰帳單查詢 + 雙月瓦斯回報 + 網頁儀表板。"""

import os

# 版本號：功能有變動時手動調整（pyproject.toml 的 version 要一起改）
__version__ = "0.31.0"

# 建置時間：在 NAS 建 Docker 映像檔時由 deploy.sh 寫入；在 Mac 上直接執行時沒有
BUILD_TIME = os.environ.get("GAS_BUILD_TIME", "").strip()
