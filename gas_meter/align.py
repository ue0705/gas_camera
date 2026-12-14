"""讀數前對齊：用一塊參考畫面找出度數窗移了多少，再平移格子。

參考圖存在 templates/align_ref.png（deploy 不會覆蓋 NAS 的 templates/）。
座標是 1280×720，和 [meter] / [decimal] 相同。沒有參考圖就完全不對齊。
"""

import json
import logging
from dataclasses import dataclass, replace
from pathlib import Path

import cv2
import numpy as np

from .config import DecimalLayout, DigitLayout, load_section

log = logging.getLogger("gas_bot")

REF_PNG = "align_ref.png"
REF_JSON = "align_ref.json"
FRAME_W, FRAME_H = 1280, 720


@dataclass(frozen=True)
class AlignSettings:
    enabled: bool = True
    max_shift_px: int = 40
    min_score: float = 0.5
    margin: int = 40


@dataclass(frozen=True)
class AlignResult:
    applied: bool
    dx: int | None
    dy: int | None
    score: float | None
    reason: str = ""  # "" / no_ref / disabled / low_score / max_shift


def load_align() -> AlignSettings:
    raw = load_section("align")
    base = AlignSettings()
    if not raw:
        return base
    return AlignSettings(
        enabled=bool(raw.get("enabled", base.enabled)),
        max_shift_px=max(1, int(raw.get("max_shift_px", base.max_shift_px))),
        min_score=float(raw.get("min_score", base.min_score)),
        margin=max(0, int(raw.get("margin", base.margin))),
    )


def ref_paths(templates_dir: Path) -> tuple[Path, Path]:
    return templates_dir / REF_PNG, templates_dir / REF_JSON


def digit_window(layout: DigitLayout, decimal: DecimalLayout | None, margin: int,
                 frame_w: int = FRAME_W, frame_h: int = FRAME_H) -> tuple[int, int, int, int]:
    """整數加小數格子的外框，再往外擴 margin。座標夾在畫面裡。"""
    left = min(cx - layout.half_width for cx in layout.centers_x)
    right = max(cx + layout.half_width + 1 for cx in layout.centers_x)
    top, bottom = layout.top, layout.bottom + 1
    if decimal is not None:
        left = min(left, min(cx - decimal.half_width for cx in decimal.centers_x))
        right = max(right, max(cx + decimal.half_width + 1 for cx in decimal.centers_x))
        top = min(top, decimal.top)
        bottom = max(bottom, decimal.bottom + 1)
    x0 = max(0, int(left) - margin)
    y0 = max(0, int(top) - margin)
    x1 = min(frame_w, int(right) + margin)
    y1 = min(frame_h, int(bottom) + margin)
    return x0, y0, x1, y1


def save_reference(gray: np.ndarray, templates_dir: Path, layout: DigitLayout,
                   decimal: DecimalLayout | None, settings: AlignSettings | None = None) -> tuple[Path, tuple[int, int, int, int]]:
    """從 1280×720 灰階圖切出參考塊並存檔。回傳 (png 路徑, 外框)。"""
    settings = settings or load_align()
    if gray.shape[1] != FRAME_W or gray.shape[0] != FRAME_H:
        gray = cv2.resize(gray, (FRAME_W, FRAME_H), interpolation=cv2.INTER_AREA)
    box = digit_window(layout, decimal, settings.margin, gray.shape[1], gray.shape[0])
    x0, y0, x1, y1 = box
    crop = gray[y0:y1, x0:x1]
    if crop.size == 0:
        raise ValueError("參考範圍是空的，請檢查 [meter] 座標")
    png, meta = ref_paths(templates_dir)
    png.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(png), crop)
    payload = {
        "x0": x0, "y0": y0, "x1": x1, "y1": y1,
        "frame_w": FRAME_W, "frame_h": FRAME_H,
        "margin": settings.margin,
        "meter": {
            "digit_centers_x": list(layout.centers_x),
            "digit_top": layout.top, "digit_bottom": layout.bottom,
            "digit_half_width": layout.half_width, "search_margin": layout.search_margin,
        },
        "decimal": None if decimal is None else {
            "centers_x": list(decimal.centers_x), "top": decimal.top, "bottom": decimal.bottom,
            "half_width": decimal.half_width,
        },
    }
    meta.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return png, box


def load_reference(templates_dir: Path) -> tuple[np.ndarray, tuple[int, int, int, int]] | None:
    png, meta = ref_paths(templates_dir)
    if not png.is_file() or not meta.is_file():
        return None
    image = cv2.imread(str(png), cv2.IMREAD_GRAYSCALE)
    if image is None:
        return None
    data = json.loads(meta.read_text(encoding="utf-8"))
    box = (int(data["x0"]), int(data["y0"]), int(data["x1"]), int(data["y1"]))
    return image, box


def _clahe(gray: np.ndarray) -> np.ndarray:
    if gray.size == 0:
        return gray
    return cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)


def locate(gray: np.ndarray, template: np.ndarray, origin: tuple[int, int],
           max_shift: int) -> tuple[int, int, float, bool]:
    """在 origin 附近 ±max_shift 找 template。回傳 (dx, dy, score, 峰值是否貼著搜尋邊界)。"""
    x0, y0 = origin
    th, tw = template.shape[:2]
    h, w = gray.shape[:2]
    sx0, sy0 = max(0, x0 - max_shift), max(0, y0 - max_shift)
    sx1, sy1 = min(w, x0 + tw + max_shift), min(h, y0 + th + max_shift)
    search = gray[sy0:sy1, sx0:sx1]
    if search.shape[0] < th + 1 or search.shape[1] < tw + 1:
        return 0, 0, 0.0, True
    result = cv2.matchTemplate(_clahe(search), _clahe(template), cv2.TM_CCOEFF_NORMED)
    _, score, _, loc = cv2.minMaxLoc(result)
    dx = int(sx0 + loc[0] - x0)
    dy = int(sy0 + loc[1] - y0)
    rh, rw = result.shape[:2]
    at_edge = loc[0] in (0, rw - 1) or loc[1] in (0, rh - 1)
    return dx, dy, float(score), at_edge


def shift_layout(layout: DigitLayout, dx: int, dy: int) -> DigitLayout:
    return replace(layout, centers_x=tuple(int(x) + dx for x in layout.centers_x),
                   top=int(layout.top) + dy, bottom=int(layout.bottom) + dy)


def shift_decimal(layout: DecimalLayout | None, dx: int, dy: int) -> DecimalLayout | None:
    if layout is None or (dx == 0 and dy == 0):
        return layout
    return replace(layout, centers_x=tuple(int(x) + dx for x in layout.centers_x),
                   top=int(layout.top) + dy, bottom=int(layout.bottom) + dy)


def align_frame(gray: np.ndarray, templates_dir: Path, settings: AlignSettings | None = None) -> AlignResult:
    """量出位移。分數不夠或峰值貼著搜尋邊界時不採用（applied=False），但仍回傳量到的值。"""
    settings = settings or load_align()
    if not settings.enabled:
        return AlignResult(False, None, None, None, "disabled")
    loaded = load_reference(templates_dir)
    if loaded is None:
        return AlignResult(False, None, None, None, "no_ref")
    template, (x0, y0, _x1, _y1) = loaded
    dx, dy, score, at_edge = locate(gray, template, (x0, y0), settings.max_shift_px)
    hit_max = at_edge or abs(dx) >= settings.max_shift_px or abs(dy) >= settings.max_shift_px
    if score < settings.min_score:
        return AlignResult(False, dx, dy, score, "low_score")
    if hit_max and (dx != 0 or dy != 0):
        return AlignResult(False, dx, dy, score, "max_shift")
    return AlignResult(True, dx, dy, score, "")


def alert_misaligned(data_dir: Path, when) -> None:
    """對齊失敗且讀數也失敗時提醒一次。同一天不重複。"""
    from .storage import add_notice, notice_sent
    from .weekly import load_weekly_settings, send_discord

    key = f"misaligned-{when.date().isoformat()}"
    if notice_sent(data_dir, key):
        return
    text = ("⚠️ 瓦斯表可能被移動了，對齊不到參考畫面，這次讀數失敗。"
            "請看儀表板的截圖，必要時重新量格子或重設對齊參考。今天不會再重複提醒。")
    settings = load_weekly_settings()
    if settings.webhook:
        send_discord(settings.webhook, text)
    else:
        log.warning("沒有設定 Discord，對齊失敗的提醒只記在網頁上：%s", text)
    add_notice(data_dir, key, "sent", text)
