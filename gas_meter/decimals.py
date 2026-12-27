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
from .digits import TEMPLATE_INSET, DigitMatch, Templates, _match_cell, _ncc, _score_glyph, score_ok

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


def _score_inner(search: np.ndarray, sample: np.ndarray) -> float:
    """只比窗子裡面的字，窗框和外面的白底不算。

    每一格的窗框都一樣，算進去會讓每個數字都很像（3 和 5 只差 0.04）；
    攝影機換角度後窗框位置又不同，同一個數字反而不像。
    實測（v0.27.1，594 格）：有把握的 574 → 591，沒有認錯。
    """
    pad = (search.shape[0] - CELL_H) // 2
    if sample.shape != (CELL_H, CELL_W) or pad < 0:
        return _score_glyph(search, sample, resize=True)
    # 樣本取中間的字，在比它大一圈的範圍裡找位置（上下 3、左右 2 像素）
    inner = search[pad + 5:pad + CELL_H - 3, pad + 6:pad + CELL_W - 6]
    return _ncc(inner, sample[8:CELL_H - 6, 8:CELL_W - 8])


def read_decimals(full_bgr: np.ndarray, layout: DecimalLayout, templates: Templates,
                  rotated: bool = False) -> DecimalReading:
    gray = cv2.cvtColor(full_bgr, cv2.COLOR_BGR2GRAY) if full_bgr.ndim == 3 else full_bgr
    if rotated:
        gray = cv2.rotate(gray, cv2.ROTATE_180)
    pad = layout.search_margin + TEMPLATE_INSET
    n = layout.read_digits
    search = [_search_cell(gray, layout, i) for i in range(n)]
    cells = [sc[pad:-pad, pad:-pad].copy() for sc in search]
    matches = [_match_cell(sc, templates, _score_inner) for sc in search]
    for i, m in enumerate(matches):
        if m.fallback and m.digit is not None:
            log.info("小數第 %d 位沒有小數樣本，用整數樣本後備認成 %s（%.2f）", i + 1, m.digit, m.score)
    return DecimalReading(matches, cells, search, layout)


def save_cells(reading: DecimalReading, folder: Path, stem: str, keep: int = 1000,
               strip_override: np.ndarray | None = None) -> str:
    """存每一格的增強圖（教數字時用來建立樣本）和一張放大預覽圖。回傳檔名前綴。

    strip_override：有給的話，{stem}.png 就寫這張（通常是攝影機原始的整排數字切出來），
    keep 要大於連續讀取一次最多的 360 筆，不然還沒讀完前面的放大圖就被清掉。
    儀表板讀數紀錄 thumb 直接看到 1 5 3 6 5 1 ? 完整機械輪，不是切散的增強格。
    沒給就 fallback 到用小數格拼接（舊行為）。
    """
    folder.mkdir(parents=True, exist_ok=True)
    for i, c in enumerate(reading.cells):
        cv2.imwrite(str(folder / f"{stem}_d{i + 1}.png"), c)
    if strip_override is not None and strip_override.size:
        preview = strip_override
    else:
        gap = np.full((CELL_H, 4), 255, np.uint8)
        preview = np.hstack([x for c in reading.cells for x in (c, gap)][:-1])
    # 放大到至少 120px 高，讓儀表板縮圖清楚
    scale = max(1.0, 120 / preview.shape[0])
    cv2.imwrite(str(folder / f"{stem}.png"),
                cv2.resize(preview, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST))
    previews = sorted(p for p in folder.glob("*.png") if "_d" not in p.stem)
    for old in previews[:-keep]:
        for f in folder.glob(old.stem + "*.png"):
            f.unlink(missing_ok=True)
    return stem


def counter_crop(gray: np.ndarray, digit_layout, decimal_layout, pad: int = 4) -> np.ndarray:
    """從對齊後的灰階畫面切出整排機械輪（整數 + 小數），一張完整的像素圖。給人眼看用。"""
    boxes = []
    if digit_layout.centers_x:
        x0 = min(cx - digit_layout.half_width for cx in digit_layout.centers_x)
        x1 = max(cx + digit_layout.half_width + 1 for cx in digit_layout.centers_x)
        boxes.append((x0, digit_layout.top, x1, digit_layout.bottom))
    if decimal_layout and decimal_layout.centers_x:
        x0 = min(cx - decimal_layout.half_width for cx in decimal_layout.centers_x)
        x1 = max(cx + decimal_layout.half_width + 1 for cx in decimal_layout.centers_x)
        boxes.append((x0, decimal_layout.top, x1, decimal_layout.bottom))
    if not boxes or gray.size == 0:
        return gray[:0, :0]
    x0 = min(b[0] for b in boxes) - pad
    y0 = min(b[1] for b in boxes) - pad
    x1 = max(b[2] for b in boxes) + pad
    y1 = max(b[3] for b in boxes) + pad
    h, w = gray.shape[:2]
    return gray[max(0, int(y0)):min(int(y1), h), max(0, int(x0)):min(int(x1), w)]


def decimal_templates(templates_dir: Path) -> Templates:
    return Templates(templates_dir / "decimal")
