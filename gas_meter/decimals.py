"""小數點後的紅色數字：從原始解析度的畫面切格子 → 對比增強（CLAHE）→ 和 templates/decimal/0~9 比對。

小數字比整數小、而且是暗紅底配暗紅字，所以：
- 用原始解析度（stream1 = 1080p）的畫面切，像素比 720p 多
- 截圖時已經用多張畫面取中位數去雜訊（capture.py）
- 每一格切下來後放大成固定大小，再做局部對比增強，讓字的筆畫浮出來
- 樣本和整數分開放（templates/decimal/），在儀表板「教數字」就會增加
從左到右讀，只保留有把握的位數：第 2 位剛好在轉、看不清楚的話，就只記到小數第 1 位。
"""

import logging
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .capture import FRAME_W
from .config import DecimalLayout
from .digits import TEMPLATE_INSET, DigitMatch, Templates, _match_cell, score_ok

log = logging.getLogger("gas_bot")

CELL_W, CELL_H = 28, 40  # 每一格放大後的固定大小（樣本圖就是這個大小）


@dataclass
class DecimalReading:
    matches: list[DigitMatch]
    cells: list[np.ndarray]   # 每一格增強後的圖（CELL_W x CELL_H），存樣本用
    search: list[np.ndarray]  # 每一格含搜尋範圍的增強圖
    layout: DecimalLayout

    def confident(self, i: int) -> bool:
        m = self.matches[i]
        if m.digit is None:
            return False
        if m.source == "ocr":
            return True
        if m.resolved and m.score >= self.layout.relaxed_min_score:
            return True
        return score_ok(m.score, m.margin, self.layout.min_score, self.layout.min_margin,
                        self.layout.relaxed_min_score, self.layout.relaxed_min_margin)

    @property
    def text(self) -> str:
        """例如 '46'、'4?'、'??'。"""
        return "".join(str(m.digit) if self.confident(i) else "?" for i, m in enumerate(self.matches))

    @property
    def known(self) -> str:
        """從左邊開始連續有把握的位數，例如 '4?' → '4'。"""
        out = ""
        for ch in self.text:
            if ch == "?":
                break
            out += ch
        return out

    def detail(self) -> str:
        return "  ".join(f"[.{i + 1}] {m.digit if m.digit is not None else '-'} ({m.score:.2f}, 差{m.margin:+.2f})"
                         for i, m in enumerate(self.matches))


def _enhance(gray: np.ndarray) -> np.ndarray:
    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(2, 3))
    out = clahe.apply(gray)
    return cv2.normalize(out, None, 0, 255, cv2.NORM_MINMAX)


def _search_cell(gray: np.ndarray, layout: DecimalLayout, i: int) -> np.ndarray:
    """第 i 位小數含搜尋範圍的格子，放大成固定比例後做對比增強。"""
    s = gray.shape[1] / FRAME_W  # 原始解析度相對 1280 的倍率（1080p = 1.5）
    cx, hw = layout.centers_x[i] * s, layout.half_width * s
    top, bottom = layout.top * s, layout.bottom * s
    k_x, k_y = CELL_W / (2 * hw), CELL_H / (bottom - top)  # 原始像素 → 固定大小的倍率
    pad = layout.search_margin + TEMPLATE_INSET            # 以固定大小的像素計
    x0, x1 = cx - hw - pad / k_x, cx + hw + pad / k_x
    y0, y1 = top - pad / k_y, bottom + pad / k_y
    h, w = gray.shape[:2]
    crop = gray[max(int(round(y0)), 0):min(int(round(y1)), h), max(int(round(x0)), 0):min(int(round(x1)), w)]
    size = (CELL_W + 2 * pad, CELL_H + 2 * pad)
    return _enhance(cv2.resize(crop, size, interpolation=cv2.INTER_CUBIC))


def read_decimals(full_bgr: np.ndarray, layout: DecimalLayout, templates: Templates,
                  rotated: bool = False) -> DecimalReading:
    gray = cv2.cvtColor(full_bgr, cv2.COLOR_BGR2GRAY) if full_bgr.ndim == 3 else full_bgr
    if rotated:
        gray = cv2.rotate(gray, cv2.ROTATE_180)
    pad = layout.search_margin + TEMPLATE_INSET
    n = layout.read_digits
    search = [_search_cell(gray, layout, i) for i in range(n)]
    cells = [sc[pad:-pad, pad:-pad].copy() for sc in search]
    matches = [_match_cell(sc, templates) for sc in search]
    for i, m in enumerate(matches):
        if m.fallback and m.digit is not None:
            log.info("小數第 %d 位沒有小數樣本，用整數樣本後備認成 %s（%.2f）", i + 1, m.digit, m.score)
    return DecimalReading(matches, cells, search, layout)


def save_cells(reading: DecimalReading, folder: Path, stem: str, keep: int = 300,
               integer_band: np.ndarray | None = None) -> str:
    """存每一格的增強圖（教數字時用來建立樣本）和一張放大預覽圖。回傳檔名前綴。

    integer_band：有給的話就當整數段附在小數段左邊，讓儀表板上一眼看到完整的數字（整數位讀錯時）。
    """
    folder.mkdir(parents=True, exist_ok=True)
    for i, c in enumerate(reading.cells):
        cv2.imwrite(str(folder / f"{stem}_d{i + 1}.png"), c)
    gap = np.full((CELL_H, 4), 255, np.uint8)
    strip = np.hstack([x for c in reading.cells for x in (c, gap)][:-1])
    if integer_band is not None and integer_band.size:
        h, w = integer_band.shape[:2]
        scaled = cv2.resize(integer_band, (max(1, int(round(w * CELL_H / h))), CELL_H),
                            interpolation=cv2.INTER_AREA)
        sep = np.full((CELL_H, 10), 230, np.uint8)
        strip = np.hstack([scaled, sep, strip])
    cv2.imwrite(str(folder / f"{stem}.png"), cv2.resize(strip, None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST))
    previews = sorted(p for p in folder.glob("*.png") if "_d" not in p.stem)
    for old in previews[:-keep]:
        for f in folder.glob(old.stem + "*.png"):
            f.unlink(missing_ok=True)
    return stem


def decimal_templates(templates_dir: Path) -> Templates:
    return Templates(templates_dir / "decimal")
