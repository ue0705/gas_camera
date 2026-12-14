"""自動學新數字：整數有 `?` 時，用「上一次確認的度數」推出這次是多少，再把那一格存成樣本。

瓦斯表只會增加、而且增加得很慢，所以這次的度數一定落在
「上次的整數」到「上次 + 這段時間最多可能用的量」之間（check.allowed）。
在這個範圍內一個一個試，留下和畫面對得上的度數：

- 有把握的那幾位：數字要一模一樣。
- 不確定的那幾位，字都要在格子正中間（和樣本的上下緣差不到 2 像素）：滾輪轉到一半時字會偏上或偏下、
  甚至切成兩截，這種格子不學。
- 不確定、但那個數字已經有樣本：要是最像的數字，分數 >= learn.min_score（例如白天畫面對夜視樣本只有 0.92）。
- 不確定、那個數字還沒有樣本：那一格不能像任何已知的數字（分數 < learn.untaught_max_score）。

只剩一個度數 → 採用。剩好幾個（通常是個位數跳到兩個都還沒教過的數字）→
距離上一筆確認讀數很近（learn.max_gap_hours 以內）才取最小的那個，否則照舊標「數字不確定」等人教。
最後還要通過合理性檢查（check.judge）才會真的存成樣本，檔名以 auto_ 開頭；
儀表板把那筆讀數標成誤讀時，會一起刪掉那次自動學的樣本。
"""

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from .config import DigitLayout, LearnSettings
from .digits import Reading, Templates, cut_cells

CENTER_TOLERANCE = 2  # 字的上下緣和樣本的中位數最多差幾個像素


@dataclass
class Inference:
    value: int | None                      # 推出來的整數度數；None = 推不出來
    teach: list[tuple[int, int]] = field(default_factory=list)  # 要存成樣本的 (位置, 數字)
    candidates: list[int] = field(default_factory=list)
    reason: str = ""


def glyph_span(cell: np.ndarray) -> tuple[int, int] | None:
    """格子裡字的上下緣（最長的一段連續「有筆畫」的列）。"""
    c = cv2.GaussianBlur(cell, (3, 3), 0).astype(float)
    w = c.shape[1]
    inner = c[:, w // 5: w - w // 5]  # 去掉左右邊框
    lo, hi = np.percentile(inner, 10), np.percentile(inner, 98)
    norm = np.clip((inner - lo) / max(hi - lo, 1.0), 0, 1)
    on = np.percentile(norm, 90, axis=1) > 0.45
    best: tuple[int, int] | None = None
    start = None
    for i, v in enumerate([*on, False]):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if best is None or i - start > best[1] - best[0] + 1:
                best = (start, i - 1)
            start = None
    return best


def reference_span(templates: Templates) -> tuple[float, float] | None:
    spans = [s for imgs in templates.samples.values() for t in imgs if (s := glyph_span(t))]
    if not spans:
        return None
    return float(np.median([s[0] for s in spans])), float(np.median([s[1] for s in spans]))


def centered(cell: np.ndarray, ref: tuple[float, float] | None) -> bool:
    """字的位置和樣本一樣（不是轉到一半的滾輪）。"""
    span = glyph_span(cell)
    if span is None or ref is None:
        return False
    return abs(span[0] - ref[0]) <= CENTER_TOLERANCE and abs(span[1] - ref[1]) <= CENTER_TOLERANCE


def infer(gray: np.ndarray, reading: Reading, layout: DigitLayout, templates: Templates,
          min_score: float, min_margin: float, last_int: int, upper: int, gap_hours: float,
          ls: LearnSettings, scale: float = 1.0) -> Inference:
    """gray 是已經轉正的 1280x720 灰階畫面。last_int ~ upper 是可能的度數範圍。"""
    n = len(reading.matches)
    upper = min(upper, 10 ** n - 1)
    cells = cut_cells(gray, layout, scale)
    ref = reference_span(templates)
    known = set(templates.known_digits)
    unsure = [i for i in range(n) if not reading.confident(i, min_score, min_margin)]
    upright = {i: centered(cells[i], ref) for i in unsure}  # 轉到一半的滾輪不學（不管像不像已知數字）

    def fits(i: int, d: int) -> bool:
        m = reading.matches[i]
        if i not in unsure:
            return m.digit == d
        if not upright[i]:
            return False
        if d in known:
            return m.digit == d and m.score >= ls.min_score and m.margin >= min_margin
        return m.score < ls.untaught_max_score

    cands = [v for v in range(last_int, upper + 1)
             if all(fits(i, int(ch)) for i, ch in enumerate(str(v).zfill(n)))]
    if not cands:
        return Inference(None, reason="範圍內沒有對得上的度數")
    if len(cands) == 1:
        value, why = cands[0], f"從上次 {last_int} 推得，範圍內只有 {cands[0]} 對得上"
    elif gap_hours <= ls.max_gap_hours:
        value, why = cands[0], f"距離上次 {last_int} 只有 {gap_hours:.1f} 小時，取最接近的 {cands[0]}"
    else:
        return Inference(None, candidates=cands, reason="可能是 " + "、".join(map(str, cands[:5])))
    digits = str(value).zfill(n)
    return Inference(value, [(i, int(digits[i])) for i in unsure], cands, why)


def auto_tag(stamp: str, position: int) -> str:
    """stamp 例如 20261212_080311（讀數時間）。"""
    return f"auto_{stamp}_p{position + 1}"


def teach(templates: Templates, gray: np.ndarray, layout: DigitLayout, inf: Inference, stamp: str,
          scale: float = 1.0) -> list[Path]:
    cells = cut_cells(gray, layout, scale)
    return [templates.add(d, cells[i], auto_tag(stamp, i)) for i, d in inf.teach]


def forget(templates_dir: Path, stamp: str) -> list[Path]:
    """刪掉某次讀數自動學的整數樣本（那筆被標成誤讀時）。"""
    removed = []
    for f in templates_dir.glob(f"[0-9]/auto_{stamp}_p*.png"):
        f.unlink()
        removed.append(f)
    return removed
