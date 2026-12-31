"""逐位數樣本比對：把每一位數字的格子和 templates/0~9 的樣本圖比對，找出最像的數字。

樣本圖是從實際截圖切下來的（用 label 指令建立）。某一位整數還沒有樣本時，改用同一數字的小數樣本（縮小後）當後備。
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .config import DigitLayout

log = logging.getLogger("gas_bot")

TEMPLATE_INSET = 3  # 樣本圖比對時往內縮的像素，讓它能在搜尋範圍內左右上下移動


def score_ok(score: float, margin: float, min_score: float, min_margin: float,
             relaxed_score: float = 0.85, relaxed_margin: float = 0.20) -> bool:
    """分數夠高，或分數稍低但和第二名差很多，都算認得。"""
    if score >= min_score and margin >= min_margin:
        return True
    return score >= relaxed_score and margin >= relaxed_margin


def _contrast(img: np.ndarray) -> np.ndarray:
    """小圖做 CLAHE，再把亮度拉到 0～255。"""
    if img is None or img.size == 0 or img.ndim != 2:
        return img
    out = img
    h, w = out.shape
    if h >= 8 and w >= 8:
        out = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(2, 2)).apply(out)
    return cv2.normalize(out, None, 0, 255, cv2.NORM_MINMAX)


def normalize_for_match(img: np.ndarray) -> np.ndarray:
    """灰階、CLAHE、亮度拉到 0～255、再輕微模糊。紅外和白天彩色用同一套再比。"""
    if img.ndim == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return _prep(_contrast(img))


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
        self.fallback: dict[int, list[np.ndarray]] = {}
        for d in range(10):
            files = sorted((root / str(d)).glob("*.png"))
            imgs = [img for f in files if (img := cv2.imread(str(f), cv2.IMREAD_GRAYSCALE)) is not None]
            if imgs:
                self.samples[d] = imgs
        self._load_fallback()

    def _load_fallback(self) -> None:
        """整數缺樣本時用小數樣本；小數缺樣本時用整數樣本。已有自己的樣本就不載。"""
        if self.root.name == "decimal":
            other = self.root.parent
        else:
            other = self.root / "decimal"
        if not other.is_dir():
            return
        for d in range(10):
            if d in self.samples:
                continue
            files = sorted((other / str(d)).glob("*.png"))
            imgs = [img for f in files if (img := cv2.imread(str(f), cv2.IMREAD_GRAYSCALE)) is not None]
            if imgs:
                self.fallback[d] = imgs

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
    second_digit: int | None = None
    fallback: bool = False   # 這一位是用另一組（小數/整數）樣本認的
    resolved: bool = False   # 相鄰數字分不出來時，用上一筆讀數選定
    source: str = ""         # "ocr" 表示這一位是本地 OCR 補上的，不是樣本比對
    ocr_confidence: float = 0.0

    @property
    def margin(self) -> float:
        return self.score - self.second


@dataclass
class Reading:
    matches: list[DigitMatch]
    rotated: bool  # 畫面上下顛倒，轉 180° 後才讀到

    def confident(self, i: int, min_score: float, min_margin: float,
                  relaxed_score: float = 0.85, relaxed_margin: float = 0.20) -> bool:
        m = self.matches[i]
        if m.digit is None:
            return False
        if m.source == "ocr":
            return True
        if m.resolved and m.score >= relaxed_score:
            return True
        return score_ok(m.score, m.margin, min_score, min_margin, relaxed_score, relaxed_margin)

    def value(self, min_score: float, min_margin: float,
              relaxed_score: float = 0.85, relaxed_margin: float = 0.20) -> int | None:
        if all(self.confident(i, min_score, min_margin, relaxed_score, relaxed_margin)
               for i in range(len(self.matches))):
            return int("".join(str(m.digit) for m in self.matches))
        return None

    def text(self, min_score: float, min_margin: float,
             relaxed_score: float = 0.85, relaxed_margin: float = 0.20) -> str:
        """例如 '153?'，? 表示那一位不確定。"""
        return "".join(str(m.digit) if self.confident(i, min_score, min_margin, relaxed_score, relaxed_margin) else "?"
                       for i, m in enumerate(self.matches))

    def detail(self) -> str:
        parts = []
        for i, m in enumerate(self.matches):
            tag = "後備" if m.fallback else ""
            if m.resolved:
                tag += "承接"
            if m.source == "ocr":
                tag += "OCR"
            parts.append(f"[{i + 1}] {m.digit if m.digit is not None else '-'} "
                         f"({m.score:.2f}, 差{m.margin:+.2f}){tag}")
        return "  ".join(parts)

    @property
    def mean_score(self) -> float:
        return sum(m.score for m in self.matches) / len(self.matches)


def _fit_fallback(tmpl: np.ndarray, search_shape: tuple[int, int]) -> np.ndarray:
    """小數樣本縮進整數格子（或反過來），維持長寬比。"""
    sh, sw = search_shape
    max_h = max(8, sh - 2)
    max_w = max(8, sw - 2)
    th, tw = tmpl.shape[:2]
    if th < 2 or tw < 2:
        return tmpl
    scale = min(max_h / th, max_w / tw)
    nw = min(max_w, max(8, int(round(tw * scale))))
    nh = min(max_h, max(8, int(round(th * scale))))
    interp = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
    return cv2.resize(tmpl, (nw, nh), interpolation=interp)


def _ncc(search: np.ndarray, tmpl: np.ndarray) -> float:
    if tmpl.size == 0 or search.size == 0:
        return -1.0
    if tmpl.shape[0] > search.shape[0] or tmpl.shape[1] > search.shape[1]:
        return -1.0
    if min(tmpl.shape) < 4:
        return -1.0
    return float(cv2.matchTemplate(search, tmpl, cv2.TM_CCOEFF_NORMED).max())


def _core(img: np.ndarray) -> np.ndarray:
    if img.shape[0] > 2 * TEMPLATE_INSET + 4 and img.shape[1] > 2 * TEMPLATE_INSET + 4:
        return img[TEMPLATE_INSET:-TEMPLATE_INSET, TEMPLATE_INSET:-TEMPLATE_INSET]
    return img


def _center_band(img: np.ndarray, frac: float = 0.2) -> np.ndarray:
    h = img.shape[0]
    a, b = int(h * frac), int(h * (1 - frac))
    if b - a >= 6:
        return img[a:b]
    return img


def _score_glyph(search: np.ndarray, tmpl: np.ndarray, resize: bool) -> float:
    """全圖、中段、以及上下各移幾個像素，取最高分。滾輪殘影多半在格子的上緣或下緣。"""
    sample = _fit_fallback(tmpl, search.shape) if resize else tmpl
    if not resize and (sample.shape[0] > search.shape[0] or sample.shape[1] > search.shape[1]):
        sample = _fit_fallback(sample, search.shape)
    s = normalize_for_match(search)
    t = normalize_for_match(sample)
    inv = cv2.bitwise_not(s)
    core = _core(t)
    scores = [_ncc(s, core), _ncc(inv, core),
              _ncc(_center_band(s), _center_band(core)),
              _ncc(_center_band(inv), _center_band(core))]
    h = s.shape[0]
    for dy in (-3, -2, -1, 1, 2, 3):
        if dy > 0:
            view = s[dy:]
        else:
            view = s[:h + dy]
        if view.shape[0] < 6:
            continue
        band = _center_band(view)
        scores.append(_ncc(band, _center_band(core)))
    return max(scores)


def _match_cell(search: np.ndarray, templates: Templates, score_own=None) -> DigitMatch:
    """score_own：和自己這組樣本怎麼算分（小數用）；沒給、或借用另一組樣本時用 _score_glyph。"""
    best: dict[int, tuple[float, bool]] = {}

    def consider(digit: int, samples: list[np.ndarray], fallback: bool) -> None:
        for sample in samples:
            score = (score_own(search, sample) if score_own and not fallback
                     else _score_glyph(search, sample, resize=fallback))
            if score < 0:
                continue
            prev = best.get(digit)
            if prev is None or score > prev[0]:
                best[digit] = (score, fallback)

    for digit, samples in templates.samples.items():
        consider(digit, samples, False)
    for digit, samples in templates.fallback.items():
        consider(digit, samples, True)
    if not best:
        return DigitMatch(None, 0.0, 0.0)
    ranked = sorted(best.items(), key=lambda kv: kv[1][0], reverse=True)
    top_d, (top_s, top_fb) = ranked[0]
    if len(ranked) > 1:
        sec_d, (sec_s, _) = ranked[1]
    else:
        sec_d, sec_s = None, 0.0
    return DigitMatch(top_d, top_s, sec_s, sec_d, top_fb, False)


def _consecutive(a: int, b: int) -> bool:
    return (a - b) % 10 in (1, 9)


def resolve_consecutive(reading: Reading, last: int | None, max_increase: int,
                        min_score: float, min_margin: float,
                        relaxed_score: float = 0.85, relaxed_margin: float = 0.20) -> Reading:
    """相鄰兩個數字分不出來時，用上一筆讀數：不能變少，增加也不能超過 max_increase。

    不是相鄰數字的模糊結果維持原樣（仍然是 ?）。
    """
    if last is None:
        return reading
    matches = list(reading.matches)
    changed = False
    for i, m in enumerate(matches):
        if m.digit is None or m.second_digit is None:
            continue
        if score_ok(m.score, m.margin, min_score, min_margin, relaxed_score, relaxed_margin):
            continue
        if not _consecutive(m.digit, m.second_digit):
            continue
        options = []
        for choice, sc in ((m.digit, m.score), (m.second_digit, m.second)):
            chars = []
            for j, other in enumerate(matches):
                digit = choice if j == i else other.digit
                if digit is None:
                    chars = []
                    break
                chars.append(str(digit))
            if not chars:
                continue
            value = int("".join(chars))
            inc = value - last
            if 0 <= inc <= max_increase and sc >= relaxed_score:
                options.append((inc, -sc, choice, sc))
        if not options:
            continue
        options.sort()
        _inc, _neg, choice, sc = options[0]
        other = m.second_digit if choice == m.digit else m.digit
        other_sc = m.second if choice == m.digit else m.score
        matches[i] = DigitMatch(choice, max(sc, other_sc), min(sc, other_sc), other, m.fallback, True)
        # 選定後把分數放在較高的那個，讓 margin 仍是兩者的差，resolved 才算認得
        if choice != m.digit:
            matches[i] = DigitMatch(choice, sc, other_sc, other, m.fallback, True)
        changed = True
        log.info("第 %d 位 %s/%s 分不出來，依上一筆 %s 選 %s", i + 1, m.digit, m.second_digit, last, choice)
    if not changed:
        return reading
    return Reading(matches, reading.rotated)


def _read(gray: np.ndarray, layout: DigitLayout, templates: Templates, rotated: bool,
          scale: float = 1.0) -> Reading:
    pad = layout.search_margin + TEMPLATE_INSET
    matches = [_match_cell(_resize_to_template(_crop(gray, layout.cell_box(i, pad)), scale), templates)
               for i in range(len(layout.centers_x))]
    for i, m in enumerate(matches):
        if m.fallback and m.digit is not None:
            log.info("第 %d 位沒有自己的樣本，用另一組樣本後備認成 %s（%.2f）", i + 1, m.digit, m.score)
    return Reading(matches, rotated)


def read_digits(gray: np.ndarray, layout: DigitLayout, templates: Templates, scale: float = 1.0,
                lock_upright: bool = False) -> Reading:
    """正向和轉 180° 都比對，取分數較高的那個方向（攝影機的「畫面翻轉」被切換也讀得到）。

    scale 是對齊後畫面上的倍率。不是 1 時，格子先拉回樣本的大小再比對。
    lock_upright：對齊參考是正的，對齊成功後畫面已經轉正，不要再因為分數略高就當成上下顛倒。
    """
    normal = _read(gray, layout, templates, rotated=False, scale=scale)
    if lock_upright:
        return normal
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
    """讀整數／切樣本用的灰階圖：縮小、對齊到參考座標，對齊成功就保持正向。"""
    from .align import align_frame, apply_align

    gray = load_gray(path)
    if gray.shape[1] != 1280 or gray.shape[0] != 720:
        gray = cv2.resize(gray, (1280, 720), interpolation=cv2.INTER_AREA)
    aligned = align_frame(gray, templates.root, layout=layout)
    work, layout_used, _dec, scale = apply_align(gray, aligned, layout, None)
    if aligned.applied:
        if abs(scale - 1.0) > 0.02 and aligned.method == "template":
            # 模板後備只移格子，樣本仍用原尺寸；呼叫端若要切樣本應走 reading 同一條
            return work
        return work
    if templates.known_digits and read_digits(work, layout_used, templates).rotated:
        work = cv2.rotate(work, cv2.ROTATE_180)
    return work


def cell_score_table(gray: np.ndarray, layout: DigitLayout, templates: Templates,
                     scale: float = 1.0) -> list[dict[int, float]]:
    """每一位對 0～9 的最高分，給受限解碼用。"""
    pad = layout.search_margin + TEMPLATE_INSET
    table = []
    for i in range(len(layout.centers_x)):
        search = _resize_to_template(_crop(gray, layout.cell_box(i, pad)), scale)
        scores: dict[int, float] = {}
        for digit, samples in templates.samples.items():
            best = -1.0
            for sample in samples:
                best = max(best, _score_glyph(search, sample, False))
            if best >= 0:
                scores[digit] = best
        for digit, samples in templates.fallback.items():
            best = scores.get(digit, -1.0)
            for sample in samples:
                best = max(best, _score_glyph(search, sample, True))
            if best >= 0:
                scores[digit] = best
        table.append(scores)
    return table


def constrained_decode(score_table: list[dict[int, float]], last: int | None, max_step: int,
                       min_digit: float = 0.82, min_gap: float = 0.03) -> tuple[int | None, str]:
    """在 {上一筆, +1, …, +max_step} 裡選最符合影像的整數。沒有影像證據就拒讀。

    某一位若明顯比該格最高分差一截（樣本是歪的、或根本不像），這個候選直接淘汰，
    避免 2 的樣本太差時被 3 的高分拐去 1543。
    """
    if last is None or not score_table:
        return None, ""
    n = len(score_table)
    ranked: list[tuple[float, float, int]] = []
    for value in range(last, min(last + max(0, max_step), 10 ** n - 1) + 1):
        digits = [int(ch) for ch in str(value).zfill(n)]
        scores = [score_table[i].get(d, 0.0) for i, d in enumerate(digits)]
        if min(scores) < min_digit:
            continue
        # 上一筆那一組放寬一點：4 被認成 5 時，4 仍可能只比最高分低 0.05
        gap = 0.06 if value == last else 0.04
        if any(scores[i] < max(score_table[i].values(), default=0.0) - gap for i in range(n)):
            continue
        ranked.append((sum(scores), min(scores), value))
    if not ranked:
        return None, "候選度數和畫面都對不上"
    ranked.sort(reverse=True)
    last_row = next((row for row in ranked if row[2] == last), None)
    if last_row is not None:
        # 上一筆還對得上畫面時，除非更大的候選明顯更好，否則不跳號（4/5、9/2 常只差一點）
        ups = [row for row in ranked if row[2] > last]
        if not ups or ups[0][0] < last_row[0] + max(min_gap, 0.05):
            return last, f"受限解碼維持 {last}（最低分 {last_row[1]:.2f}）"
        if len(ups) > 1 and ups[0][0] - ups[1][0] < min_gap:
            return None, f"候選 {ups[0][2]} 和 {ups[1][2]} 分不出來"
        return ups[0][2], f"受限解碼選 {ups[0][2]}（最低分 {ups[0][1]:.2f}）"
    # 上一筆對不上畫面：只接受每一位都幾乎是該格最高分的進位，避免 2 沒證據時跳去 1543
    strict: list[tuple[float, float, int]] = []
    for value in range(last + 1, min(last + max(0, max_step), 10 ** n - 1) + 1):
        digits = [int(ch) for ch in str(value).zfill(n)]
        scores = [score_table[i].get(d, 0.0) for i, d in enumerate(digits)]
        if min(scores) < min_digit:
            continue
        if any(scores[i] < max(score_table[i].values(), default=0.0) - 0.015 for i in range(n)):
            continue
        strict.append((sum(scores), min(scores), value))
    if not strict:
        return None, "候選度數和畫面都對不上"
    strict.sort(reverse=True)
    if len(strict) > 1 and strict[0][0] - strict[1][0] < min_gap:
        return None, f"候選 {strict[0][2]} 和 {strict[1][2]} 分不出來"
    return strict[0][2], f"受限解碼選 {strict[0][2]}（最低分 {strict[0][1]:.2f}）"
