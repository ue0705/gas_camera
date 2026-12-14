"""逐位數樣本比對：把每一位數字的格子和 templates/0~9 的樣本圖比對，找出最像的數字。

樣本圖是從實際截圖切下來的（用 label 指令建立），所以光線、字型、模糊程度都和實際畫面一致，
比通用 OCR 穩定得多。缺點是每個數字都要先有樣本：沒看過的數字會被判定為「不確定」，不會亂猜。
"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .config import DigitLayout

TEMPLATE_INSET = 3  # 樣本圖比對時往內縮的像素，讓它能在搜尋範圍內左右上下移動


def load_gray(path: Path) -> np.ndarray:
    gray = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if gray is None:
        raise SystemExit(f"讀不到圖片：{path}")
    return gray


def _prep(img: np.ndarray) -> np.ndarray:
    return cv2.GaussianBlur(img, (3, 3), 0)


def _crop(gray: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
    x0, y0, x1, y1 = box
    h, w = gray.shape[:2]
    return gray[max(y0, 0):min(y1, h), max(x0, 0):min(x1, w)]


def _resize_to_template(crop: np.ndarray, scale: float) -> np.ndarray:
    """對齊把格子縮放之後，拉回樣本原本的大小再比對。scale 是畫面上的倍率。"""
    if crop.size == 0 or abs(scale - 1.0) <= 0.02:
        return crop
    tw = max(1, int(round(crop.shape[1] / scale)))
    th = max(1, int(round(crop.shape[0] / scale)))
    if (tw, th) == (crop.shape[1], crop.shape[0]):
        return crop
    interp = cv2.INTER_AREA if scale > 1.0 else cv2.INTER_CUBIC
    return cv2.resize(crop, (tw, th), interpolation=interp)


def cut_cells(gray: np.ndarray, layout: DigitLayout, scale: float = 1.0) -> list[np.ndarray]:
    """切出每一位數字的格子（存成樣本用）。scale 不是 1 時拉回原本大小。"""
    return [_resize_to_template(_crop(gray, layout.cell_box(i)).copy(), scale)
            for i in range(len(layout.centers_x))]


class Templates:
    """templates/<數字>/*.png 的樣本圖。"""

    def __init__(self, root: Path):
        self.root = root
        self.samples: dict[int, list[np.ndarray]] = {}
        for d in range(10):
            files = sorted((root / str(d)).glob("*.png"))
            imgs = [img for f in files if (img := cv2.imread(str(f), cv2.IMREAD_GRAYSCALE)) is not None]
            if imgs:
                self.samples[d] = imgs

    @property
    def known_digits(self) -> list[int]:
        return sorted(self.samples)

    def count(self) -> dict[int, int]:
        return {d: len(v) for d, v in sorted(self.samples.items())}

    def add(self, digit: int, cell: np.ndarray, tag: str) -> Path:
        out = self.root / str(digit) / f"{tag}.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out), cell)
        self.samples.setdefault(digit, []).append(cell)
        return out


@dataclass
class DigitMatch:
    digit: int | None  # 最像的數字（沒有任何樣本時為 None）
    score: float       # 最像的分數，1.0 = 完全相同
    second: float      # 第二像的數字的分數

    @property
    def margin(self) -> float:
        return self.score - self.second


@dataclass
class Reading:
    matches: list[DigitMatch]
    rotated: bool  # 畫面上下顛倒，轉 180° 後才讀到

    def confident(self, i: int, min_score: float, min_margin: float) -> bool:
        m = self.matches[i]
        return m.digit is not None and m.score >= min_score and m.margin >= min_margin

    def value(self, min_score: float, min_margin: float) -> int | None:
        if all(self.confident(i, min_score, min_margin) for i in range(len(self.matches))):
            return int("".join(str(m.digit) for m in self.matches))
        return None

    def text(self, min_score: float, min_margin: float) -> str:
        """例如 '153?'，? 表示那一位不確定。"""
        return "".join(str(m.digit) if self.confident(i, min_score, min_margin) else "?"
                       for i, m in enumerate(self.matches))

    def detail(self) -> str:
        return "  ".join(f"[{i + 1}] {m.digit if m.digit is not None else '-'} "
                         f"({m.score:.2f}, 差{m.margin:+.2f})" for i, m in enumerate(self.matches))

    @property
    def mean_score(self) -> float:
        return sum(m.score for m in self.matches) / len(self.matches)


def _match_cell(search: np.ndarray, templates: Templates) -> DigitMatch:
    s = _prep(search)
    best_per_digit: dict[int, float] = {}
    for d, samples in templates.samples.items():
        for t in samples:
            core = _prep(t)[TEMPLATE_INSET:-TEMPLATE_INSET, TEMPLATE_INSET:-TEMPLATE_INSET]
            if core.shape[0] > s.shape[0] or core.shape[1] > s.shape[1]:
                continue
            score = float(cv2.matchTemplate(s, core, cv2.TM_CCOEFF_NORMED).max())
            best_per_digit[d] = max(score, best_per_digit.get(d, -1.0))
    if not best_per_digit:
        return DigitMatch(None, 0.0, 0.0)
    ranked = sorted(best_per_digit.items(), key=lambda kv: kv[1], reverse=True)
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    return DigitMatch(ranked[0][0], ranked[0][1], second)


def _read(gray: np.ndarray, layout: DigitLayout, templates: Templates, rotated: bool,
          scale: float = 1.0) -> Reading:
    pad = layout.search_margin + TEMPLATE_INSET
    matches = [_match_cell(_resize_to_template(_crop(gray, layout.cell_box(i, pad)), scale), templates)
               for i in range(len(layout.centers_x))]
    return Reading(matches, rotated)


def read_digits(gray: np.ndarray, layout: DigitLayout, templates: Templates, scale: float = 1.0) -> Reading:
    """正向和轉 180° 都比對，取分數較高的那個方向（攝影機的「畫面翻轉」被切換也讀得到）。

    scale 是對齊後畫面上的倍率。不是 1 時，格子先拉回樣本的大小再比對。
    """
    normal = _read(gray, layout, templates, rotated=False, scale=scale)
    flipped = _read(cv2.rotate(gray, cv2.ROTATE_180), layout, templates, rotated=True, scale=scale)
    return flipped if flipped.mean_score > normal.mean_score else normal


def oriented(gray: np.ndarray, reading: Reading) -> np.ndarray:
    return cv2.rotate(gray, cv2.ROTATE_180) if reading.rotated else gray


def debug_sheet(gray: np.ndarray, layout: DigitLayout, out_path: Path, scale: int = 6) -> Path:
    """把度數窗附近放大並畫出格子，用來檢查 config.toml 的位置有沒有對準。"""
    color = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    for i in range(len(layout.centers_x)):
        x0, y0, x1, y1 = layout.cell_box(i)
        cv2.rectangle(color, (x0, y0), (x1 - 1, y1 - 1), (0, 0, 255), 1)
    x0 = layout.cell_box(0)[0] - 30
    x1 = layout.cell_box(len(layout.centers_x) - 1)[2] + 30
    y0, y1 = layout.top - 30, layout.bottom + 30
    region = _crop(color, (x0, y0, x1, y1))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_path), cv2.resize(region, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST))
    return out_path


def sample_tag(source: Path, position: int) -> str:
    return f"{datetime.now():%Y%m%d_%H%M%S}_{source.stem}_p{position + 1}"


def save_digit_templates(templates: Templates, gray: np.ndarray, layout: DigitLayout,
                         digits: str, tag_for) -> list[Path]:
    """把每一位格子存成 digits 對應的樣本。tag_for(i) 產生檔名（不含資料夾）。"""
    cells = cut_cells(gray, layout)
    return [templates.add(int(ch), cells[i], tag_for(i)) for i, ch in enumerate(digits)]


def meter_gray(path: Path, templates: Templates, layout: DigitLayout) -> np.ndarray:
    """讀整數用的灰階圖：不是 1280x720 就縮小，畫面上下顛倒就轉正。"""
    gray = load_gray(path)
    if gray.shape[1] != 1280 or gray.shape[0] != 720:
        gray = cv2.resize(gray, (1280, 720), interpolation=cv2.INTER_AREA)
    if templates.known_digits and read_digits(gray, layout, templates).rotated:
        gray = cv2.rotate(gray, cv2.ROTATE_180)
    return gray
