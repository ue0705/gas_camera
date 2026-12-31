"""讀數前對齊：先用特徵點單應把畫面拉回參考座標，不行再全畫面多尺度比對。

參考圖存在 templates/align_ref.png（deploy 不會覆蓋 NAS 的 templates/）。
座標是 1280×720，和 [meter] / [decimal] 相同。沒有參考圖就完全不對齊。

單應成功時，畫面被拉正，整數和小數仍用原本的格子。
退回模板比對時，依 (dx, dy, scale) 平移並縮放格子（以參考圖左上角為原點）。
"""

import json
import logging
import math
from dataclasses import dataclass, replace
from pathlib import Path

import cv2
import numpy as np

from .config import DecimalLayout, DigitLayout, load_section

log = logging.getLogger("gas_bot")

REF_PNG = "align_ref.png"
REF_JSON = "align_ref.json"
FRAME_W, FRAME_H = 1280, 720
_COARSE = 4


@dataclass(frozen=True)
class AlignSettings:
    enabled: bool = True
    max_shift_px: int = 0          # 0 = 模板後備搜整張圖；單應一律搜整張
    min_score: float = 0.5
    margin: int = 80
    scale_min: float = 0.6
    scale_max: float = 1.4
    scale_step: float = 0.05
    min_inliers: int = 15
    min_inlier_ratio: float = 0.25


@dataclass(frozen=True)
class AlignResult:
    applied: bool
    dx: int | None
    dy: int | None
    scale: float | None
    score: float | None
    reason: str = ""               # "" / no_ref / disabled / low_score / max_shift
    method: str = "none"           # homography / template / none
    inliers: int | None = None
    homography: np.ndarray | None = None   # 新畫面 → 參考座標
    quad: tuple | None = None      # 參考塊四角在新畫面的位置 (TL, TR, BR, BL)
    origin: tuple[int, int, int, int] | None = None


def load_align() -> AlignSettings:
    raw = load_section("align")
    base = AlignSettings()
    if not raw:
        return base
    step = float(raw.get("scale_step", base.scale_step))
    return AlignSettings(
        enabled=bool(raw.get("enabled", base.enabled)),
        max_shift_px=max(0, int(raw.get("max_shift_px", base.max_shift_px))),
        min_score=float(raw.get("min_score", base.min_score)),
        margin=max(0, int(raw.get("margin", base.margin))),
        scale_min=float(raw.get("scale_min", base.scale_min)),
        scale_max=float(raw.get("scale_max", base.scale_max)),
        scale_step=step if step > 0 else base.scale_step,
        min_inliers=max(4, int(raw.get("min_inliers", base.min_inliers))),
        min_inlier_ratio=float(raw.get("min_inlier_ratio", base.min_inlier_ratio)),
    )


def ref_paths(templates_dir: Path, label: str = "") -> tuple[Path, Path]:
    if label:
        return templates_dir / f"align_ref_{label}.png", templates_dir / f"align_ref_{label}.json"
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
                   decimal: DecimalLayout | None, settings: AlignSettings | None = None,
                   label: str = "") -> tuple[Path, tuple[int, int, int, int]]:
    """從 1280×720 灰階圖切出參考塊並存檔。回傳 (png 路徑, 外框)。"""
    settings = settings or load_align()
    if gray.ndim == 3:
        gray = cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY)
    if gray.shape[1] != FRAME_W or gray.shape[0] != FRAME_H:
        gray = cv2.resize(gray, (FRAME_W, FRAME_H), interpolation=cv2.INTER_AREA)
    box = digit_window(layout, decimal, settings.margin, gray.shape[1], gray.shape[0])
    x0, y0, x1, y1 = box
    crop = gray[y0:y1, x0:x1]
    if crop.size == 0:
        raise ValueError("參考範圍是空的，請檢查 [meter] 座標")
    png, meta = ref_paths(templates_dir, label)
    png.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(png), crop)
    payload = {
        "x0": x0, "y0": y0, "x1": x1, "y1": y1,
        "frame_w": FRAME_W, "frame_h": FRAME_H,
        "margin": settings.margin,
        "label": label,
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


def load_reference(templates_dir: Path) -> tuple[np.ndarray, tuple[int, int, int, int], dict] | None:
    refs = load_references(templates_dir)
    if not refs:
        return None
    image, box, data, _label = refs[0]
    return image, box, data


def load_references(templates_dir: Path) -> list[tuple[np.ndarray, tuple[int, int, int, int], dict, str]]:
    """預設參考，以及白天、夜視各一張（有檔才算）。對齊時每張都試，取得分最高的。"""
    found = []
    for label in ("", "day", "night"):
        png, meta_path = ref_paths(templates_dir, label)
        if not png.is_file() or not meta_path.is_file():
            continue
        image = cv2.imread(str(png), cv2.IMREAD_GRAYSCALE)
        if image is None:
            continue
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        box = (int(data["x0"]), int(data["y0"]), int(data["x1"]), int(data["y1"]))
        found.append((image, box, data, label or str(data.get("label") or "")))
    return found


def _clahe(gray: np.ndarray) -> np.ndarray:
    if gray.size == 0 or gray.ndim != 2:
        return gray
    return cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)


def _for_features(gray: np.ndarray) -> np.ndarray:
    """單應和數字比對共用：灰階、CLAHE、亮度拉滿、再輕微模糊。紅外和白天彩色才比較得起來。"""
    from .digits import normalize_for_match
    return normalize_for_match(gray)


def _gradient(gray: np.ndarray) -> np.ndarray:
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.magnitude(gx, gy)
    return cv2.normalize(mag, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)


def _detector():
    """SIFT 對縮放和透視比較穩；沒有就用 ORB。"""
    if hasattr(cv2, "SIFT_create"):
        return cv2.SIFT_create(nfeatures=2500, contrastThreshold=0.02, edgeThreshold=12), cv2.NORM_L2
    return cv2.ORB_create(nfeatures=4000, fastThreshold=7), cv2.NORM_HAMMING


def _scales(settings: AlignSettings) -> list[float]:
    values = []
    s = settings.scale_min
    while s <= settings.scale_max + 1e-6:
        values.append(round(s, 4))
        s += settings.scale_step
    return values or [1.0]


def _apply_h(H: np.ndarray, x: float, y: float) -> tuple[float, float]:
    p = H @ np.array([x, y, 1.0], dtype=np.float64)
    if abs(p[2]) < 1e-8:
        return float(x), float(y)
    return float(p[0] / p[2]), float(p[1] / p[2])


def _quad_of(H_crop_to_frame: np.ndarray, tw: int, th: int) -> np.ndarray:
    pts = np.array([[0, 0], [tw, 0], [tw, th], [0, th]], dtype=np.float32).reshape(-1, 1, 2)
    return cv2.perspectiveTransform(pts, H_crop_to_frame).reshape(-1, 2)


def _signed_area(quad: np.ndarray) -> float:
    x, y = quad[:, 0], quad[:, 1]
    return float(0.5 * (np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def _convex(quad: np.ndarray) -> bool:
    signs = []
    for i in range(4):
        a, b, c = quad[i], quad[(i + 1) % 4], quad[(i + 2) % 4]
        cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
        signs.append(cross)
    return all(s > 0 for s in signs) or all(s < 0 for s in signs)


def _quad_scale(quad: np.ndarray, tw: int, th: int) -> float:
    def dist(a, b) -> float:
        return float(np.hypot(b[0] - a[0], b[1] - a[1]))
    width = 0.5 * (dist(quad[0], quad[1]) + dist(quad[3], quad[2]))
    height = 0.5 * (dist(quad[0], quad[3]) + dist(quad[1], quad[2]))
    if tw < 1 or th < 1 or width < 1 or height < 1:
        return 0.0
    return math.sqrt((width / tw) * (height / th))


def _sane_quad(quad: np.ndarray, tw: int, th: int, settings: AlignSettings) -> bool:
    if not _convex(quad) or _signed_area(quad) <= 0:
        return False
    scale = _quad_scale(quad, tw, th)
    lo, hi = settings.scale_min * 0.85, settings.scale_max * 1.15
    return lo <= scale <= hi


def scale_homography(H_frame_to_ref: np.ndarray, width: int) -> np.ndarray:
    """1280 座標的單應，換成這張圖的像素（寬不是 1280 時，例如 1080p）。"""
    if width == FRAME_W:
        return H_frame_to_ref
    s = width / FRAME_W
    S = np.array([[s, 0, 0], [0, s, 0], [0, 0, 1]], dtype=np.float64)
    return S @ H_frame_to_ref @ np.linalg.inv(S)


def rectify(image: np.ndarray, H_frame_to_ref: np.ndarray) -> np.ndarray:
    """把畫面拉回參考拍攝時的 1280×720 座標（圖比較大時同比例放大）。"""
    h, w = image.shape[:2]
    H = scale_homography(H_frame_to_ref, w)
    return cv2.warpPerspective(image, H, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def _digit_mask(shape: tuple[int, int], meta: dict) -> np.ndarray:
    """參考塊裡，數字輪盤的位置標成 False（那些數字會轉，不拿來算分數）。"""
    mask = np.ones(shape, dtype=bool)
    x0, y0 = int(meta.get("x0", 0)), int(meta.get("y0", 0))

    def blank(cx: float, top: float, bottom: float, half: float) -> None:
        xa = int(round(cx - half - x0))
        xb = int(round(cx + half + 1 - x0))
        ya = int(round(top - y0))
        yb = int(round(bottom + 1 - y0))
        ya, yb = max(0, ya), min(shape[0], yb)
        xa, xb = max(0, xa), min(shape[1], xb)
        if xb > xa and yb > ya:
            mask[ya:yb, xa:xb] = False

    meter = meta.get("meter") or {}
    if meter.get("digit_centers_x"):
        for cx in meter["digit_centers_x"]:
            blank(float(cx), float(meter["digit_top"]), float(meter["digit_bottom"]), float(meter["digit_half_width"]))
    dec = meta.get("decimal") or None
    if dec and dec.get("centers_x"):
        for cx in dec["centers_x"]:
            blank(float(cx), float(dec["top"]), float(dec["bottom"]), float(dec["half_width"]))
    return mask


def masked_ncc(region: np.ndarray, template: np.ndarray, mask: np.ndarray) -> float:
    """遮罩後的正規化互相關。亮度、對比整片改變不會影響分數。"""
    if region.shape != template.shape:
        region = cv2.resize(region, (template.shape[1], template.shape[0]), interpolation=cv2.INTER_AREA)
    if mask.shape != template.shape:
        mask = cv2.resize(mask.astype(np.uint8), (template.shape[1], template.shape[0]),
                          interpolation=cv2.INTER_NEAREST).astype(bool)
    sel = mask.reshape(-1)
    if int(sel.sum()) < 80:
        sel = np.ones(template.size, dtype=bool)
    a = region.reshape(-1)[sel].astype(np.float64)
    b = template.reshape(-1)[sel].astype(np.float64)
    a -= a.mean()
    b -= b.mean()
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denom < 1e-6:
        return 0.0
    return float(np.dot(a, b) / denom)


def _match_homography(gray: np.ndarray, template: np.ndarray, origin: tuple[int, int, int, int],
                      meta: dict, settings: AlignSettings) -> AlignResult | None:
    x0, y0, x1, y1 = origin
    th, tw = template.shape[:2]
    det, norm = _detector()
    feat_t = _for_features(template)
    feat_f = _for_features(gray)
    kp_t, des_t = det.detectAndCompute(feat_t, None)
    kp_f, des_f = det.detectAndCompute(feat_f, None)
    if des_t is None or des_f is None or len(kp_t) < 8 or len(kp_f) < 8:
        return None
    pairs = cv2.BFMatcher(norm).knnMatch(des_t, des_f, k=2)
    good = []
    for pair in pairs:
        if len(pair) < 2:
            continue
        m, n = pair
        if m.distance < 0.75 * n.distance:
            good.append(m)
    if len(good) < settings.min_inliers:
        return None
    src = np.float32([kp_t[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst = np.float32([kp_f[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    H_crop, mask = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
    if H_crop is None or mask is None:
        return None
    inliers = int(mask.sum())
    ratio = inliers / len(good)
    quad = _quad_of(H_crop.astype(np.float64), tw, th)
    if inliers < settings.min_inliers or ratio < settings.min_inlier_ratio or not _sane_quad(quad, tw, th, settings):
        return None
    try:
        T = np.array([[1, 0, -x0], [0, 1, -y0], [0, 0, 1]], dtype=np.float64)
        H_frame_to_ref = np.linalg.inv(H_crop.astype(np.float64) @ T)
    except np.linalg.LinAlgError:
        return None
    scale = _quad_scale(quad, tw, th)
    dx = int(round(quad[0, 0] - x0))
    dy = int(round(quad[0, 1] - y0))
    # 單應不受 max_shift_px 限制。NAS 的舊設定常還寫著 40，那正好是這次要解決的情況。
    warped = rectify(gray, H_frame_to_ref)
    region = warped[y0:y1, x0:x1]
    mask = _digit_mask(template.shape, meta)
    # 亮度相關、CLAHE、梯度三者取高的，日夜紅外才不會因為對比不同被刷掉
    score = max(masked_ncc(region, template, mask),
                masked_ncc(_clahe(region), _clahe(template), mask),
                masked_ncc(_gradient(region), _gradient(template), mask))
    reason = "" if score >= settings.min_score else "low_score"
    return AlignResult(reason == "", dx, dy, scale, score, reason, "homography", inliers,
                       H_frame_to_ref, tuple((float(p[0]), float(p[1])) for p in quad), origin)


def _match_at(search: np.ndarray, tmpl: np.ndarray):
    th, tw = tmpl.shape[:2]
    sh, sw = search.shape[:2]
    if th < 8 or tw < 8 or sh < th + 1 or sw < tw + 1:
        return None
    result = cv2.matchTemplate(search, tmpl, cv2.TM_CCOEFF_NORMED)
    _, score, _, loc = cv2.minMaxLoc(result)
    rh, rw = result.shape[:2]
    at_edge = loc[0] in (0, rw - 1) or loc[1] in (0, rh - 1)
    return float(score), int(loc[0]), int(loc[1]), at_edge


def _search_template(frame: np.ndarray, template: np.ndarray, origin: tuple[int, int],
                     settings: AlignSettings) -> tuple[float, int, int, float, bool] | None:
    """由粗到細的多尺度比對。回傳 (score, dx, dy, scale, 是否貼著搜尋邊界)。"""
    x0, y0 = origin
    th, tw = template.shape[:2]
    h, w = frame.shape[:2]
    scales = _scales(settings)
    if settings.max_shift_px <= 0:
        sx0, sy0, sx1, sy1 = 0, 0, w, h
    else:
        reach = settings.max_shift_px
        sx0 = max(0, int(x0 - reach))
        sy0 = max(0, int(y0 - reach))
        sx1 = min(w, int(math.ceil(x0 + reach + tw * settings.scale_max)))
        sy1 = min(h, int(math.ceil(y0 + reach + th * settings.scale_max)))
    search = frame[sy0:sy1, sx0:sx1]
    cw = max(16, search.shape[1] // _COARSE)
    ch = max(16, search.shape[0] // _COARSE)
    fx, fy = search.shape[1] / cw, search.shape[0] / ch
    search_c = cv2.resize(search, (cw, ch), interpolation=cv2.INTER_AREA)
    best = None
    for scale in scales:
        tws = max(8, int(round(tw * scale / fx)))
        ths = max(8, int(round(th * scale / fy)))
        tmpl = cv2.resize(template, (tws, ths), interpolation=cv2.INTER_AREA)
        hit = _match_at(search_c, tmpl)
        if hit is None:
            continue
        score, lx, ly, edge = hit
        if best is None or score > best[0]:
            best = (score, scale, sx0 + lx * fx, sy0 + ly * fy, edge)
    if best is None:
        return None
    _, scale, mx, my, edge = best
    step = settings.scale_step
    refine = [scale]
    for delta in (-step, step):
        nxt = round(scale + delta, 4)
        if settings.scale_min - 1e-6 <= nxt <= settings.scale_max + 1e-6:
            refine.append(nxt)
    pad = _COARSE * 3
    refined = None
    for scale in refine:
        tws = max(8, int(round(tw * scale)))
        ths = max(8, int(round(th * scale)))
        interp = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
        tmpl = cv2.resize(template, (tws, ths), interpolation=interp)
        rx0 = max(0, int(mx) - pad)
        ry0 = max(0, int(my) - pad)
        rx1 = min(w, int(mx) + pad + tws)
        ry1 = min(h, int(my) + pad + ths)
        hit = _match_at(frame[ry0:ry1, rx0:rx1], tmpl)
        if hit is None:
            continue
        score, lx, ly, _ = hit
        if refined is None or score > refined[0]:
            refined = (score, scale, rx0 + lx, ry0 + ly, edge)
    if refined is None:
        return None
    score, scale, mx, my, edge = refined
    dx = int(round(mx - x0))
    dy = int(round(my - y0))
    limited = settings.max_shift_px > 0 and (edge or abs(dx) >= settings.max_shift_px or abs(dy) >= settings.max_shift_px)
    return score, dx, dy, float(scale), limited


def locate_multiscale(gray: np.ndarray, template: np.ndarray, origin: tuple[int, int],
                      settings: AlignSettings) -> AlignResult:
    """全畫面（或 ±max_shift）多尺度模板比對。灰階 CLAHE，分數不夠再試梯度。"""
    x0, y0 = origin[0], origin[1]
    box = (x0, y0, x0 + template.shape[1], y0 + template.shape[0])
    prepared = _clahe(gray), _clahe(template)
    hit = _search_template(prepared[0], prepared[1], (x0, y0), settings)
    if hit is None or hit[0] < settings.min_score:
        grad = _search_template(_gradient(gray), _gradient(template), (x0, y0), settings)
        if grad is not None and (hit is None or grad[0] > hit[0]):
            hit = grad
    if hit is None:
        return AlignResult(False, None, None, None, 0.0, "low_score", "template", None, None, None, box)
    score, dx, dy, scale, limited = hit
    reason = "max_shift" if limited else ("" if score >= settings.min_score else "low_score")
    return AlignResult(reason == "", dx, dy, scale, score, reason, "template", None, None, None, box)


def layout_from_meta(meta: dict) -> tuple[DigitLayout | None, DecimalLayout | None]:
    meter = meta.get("meter") or {}
    layout = None
    if meter.get("digit_centers_x"):
        layout = DigitLayout(
            centers_x=tuple(int(x) for x in meter["digit_centers_x"]),
            top=int(meter["digit_top"]), bottom=int(meter["digit_bottom"]),
            half_width=int(meter["digit_half_width"]),
            search_margin=int(meter.get("search_margin", 6)),
        )
    dec = meta.get("decimal") or None
    decimal = None
    if dec and dec.get("centers_x"):
        decimal = DecimalLayout(
            read_digits=min(2, len(dec["centers_x"])),
            centers_x=tuple(int(x) for x in dec["centers_x"]),
            top=int(dec["top"]), bottom=int(dec["bottom"]),
            half_width=int(dec["half_width"]), search_margin=3,
            min_score=0.80, min_margin=0.05,
        )
    return layout, decimal


def window_sanity(gray: np.ndarray, layout: DigitLayout,
                  decimal: DecimalLayout | None = None) -> tuple[bool, float]:
    """切出來的數字窗是否像瓦斯表：左半要有黑底整數輪、對比夠、不是灰牆或螺絲。

    回傳 (通過, 分數)。分數愈高愈像正確的度數窗。
    """
    from .decimals import counter_crop

    if gray.ndim == 3:
        gray = cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY)
    strip = counter_crop(gray, layout, decimal, pad=4)
    if strip.size == 0:
        return False, 0.0
    mid = max(1, strip.shape[1] // 2)
    left = strip[:, :mid]
    dark = float((left < 90).mean())
    contrast = float(left.std())
    mean = float(left.mean())
    # 灰牆／螺絲：偏亮、幾乎沒有黑輪
    if dark < 0.35 and mean > 120:
        return False, dark * 0.3 + min(contrast / 50.0, 1.0) * 0.2
    ok = contrast >= 12.0 and (dark >= 0.35 or contrast >= 25.0)
    score = dark * 0.65 + min(contrast / 40.0, 1.0) * 0.35
    return ok, float(score)


def apply_align(gray: np.ndarray, result: AlignResult, layout: DigitLayout,
                decimal: DecimalLayout | None) -> tuple[np.ndarray, DigitLayout, DecimalLayout | None, float]:
    """依對齊結果得到要比對的畫面與格子。"""
    work = gray
    digit_scale = 1.0
    out_layout, out_dec = layout, decimal
    if result.applied and result.method == "homography" and result.homography is not None:
        work = rectify(gray, result.homography)
    elif result.applied and result.method == "template" and result.origin and result.dx is not None:
        origin = (result.origin[0], result.origin[1])
        digit_scale = result.scale or 1.0
        out_layout = transform_layout(layout, origin, result.dx, result.dy or 0, digit_scale)
        out_dec = transform_decimal(decimal, origin, result.dx, result.dy or 0, digit_scale)
    return work, out_layout, out_dec, digit_scale


def _candidate_sane(gray: np.ndarray, found: AlignResult, layout: DigitLayout | None,
                    decimal: DecimalLayout | None) -> tuple[bool, float]:
    if layout is None:
        return True, 1.0
    work, lay, dec, _scale = apply_align(gray, found, layout, decimal)
    return window_sanity(work, lay, dec)


def align_frame(gray: np.ndarray, templates_dir: Path, settings: AlignSettings | None = None,
                layout: DigitLayout | None = None, decimal: DecimalLayout | None = None) -> AlignResult:
    """先單應，不過關再模板。分數不夠或位移超出 max_shift 時不採用，但仍回傳量到的值。

    切出數字窗後做健全性檢查：左半必須像黑底整數輪。不通過就改試其他參考／階段／模板後備，
    同一張圖重切，不重新截圖。1.30 這種大縮放只要窗是對的仍接受；窗不對就丟掉，不管分數多高。
    """
    settings = settings or load_align()
    if gray.ndim == 3:
        gray = cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY)
    if gray.shape[1] != FRAME_W or gray.shape[0] != FRAME_H:
        gray = cv2.resize(gray, (FRAME_W, FRAME_H), interpolation=cv2.INTER_AREA)
    if not settings.enabled:
        return AlignResult(False, None, None, None, None, "disabled", "none")
    refs = load_references(templates_dir)
    if not refs:
        return AlignResult(False, None, None, None, None, "no_ref", "none")

    if layout is None:
        layout, meta_dec = layout_from_meta(refs[0][2])
        if decimal is None:
            decimal = meta_dec

    def consider(found: AlignResult | None, label: str) -> AlignResult | None:
        if found is None:
            return None
        if found.applied:
            name = {"day": "白天", "night": "夜視"}.get(label, "預設")
            log.info("對齊採用%s參考（%s，分數 %.2f）", name, found.method, found.score or 0)
        return found

    stages = (
        lambda g, t: (g, t),
        lambda g, t: (cv2.equalizeHist(g), cv2.equalizeHist(t)),
        lambda g, t: (cv2.bitwise_not(g), cv2.bitwise_not(t)),
    )
    sane: list[tuple[float, float, AlignResult, str]] = []
    best_fail: AlignResult | None = None
    unsound: AlignResult | None = None
    for stage in stages:
        for template, box, meta, label in refs:
            vg, vt = stage(gray, template)
            found = _match_homography(vg, vt, box, meta, settings)
            if found is None:
                continue
            if found.applied:
                ok, sanity = _candidate_sane(gray, found, layout, decimal)
                if ok:
                    sane.append((sanity, found.score or 0.0, found, label))
                else:
                    log.warning("對齊候選窗不健全（分數 %.2f 縮放 %.2f），改試其他候選",
                                found.score or 0, found.scale or 0)
                    if unsound is None or (found.score or 0) > (unsound.score or 0):
                        unsound = found
            elif best_fail is None or (found.score or 0) > (best_fail.score or 0):
                best_fail = found
        if sane:
            sane.sort(key=lambda x: (x[0], x[1]), reverse=True)
            _san, _sc, found, label = sane[0]
            return consider(found, label)

    best_template: AlignResult | None = None
    best_template_label = ""
    best_template_sanity = -1.0
    for template, box, _meta, label in refs:
        backup = locate_multiscale(gray, template, (box[0], box[1]), settings)
        if not backup.applied:
            if best_template is None or (backup.score or 0) > (best_template.score or 0):
                best_template = backup
                best_template_label = label
            continue
        ok, sanity = _candidate_sane(gray, backup, layout, decimal)
        if ok and sanity > best_template_sanity:
            best_template = backup
            best_template_label = label
            best_template_sanity = sanity
        elif not ok:
            log.warning("模板對齊窗不健全（分數 %.2f），不採用", backup.score or 0)
    if best_template is not None and best_template.applied and best_template_sanity >= 0:
        return consider(best_template, best_template_label)

    # 原本格子就切得到黑底整數輪：不必硬套一個窗不對的大變換
    if layout is not None:
        ok, sanity = window_sanity(gray, layout, decimal)
        if ok:
            ident = AlignResult(True, 0, 0, 1.0, max(0.5, sanity), "", "none", None, None, None,
                                refs[0][1])
            log.info("對齊候選都不健全，原本格子的數字窗通過檢查，改用固定位置")
            return ident

    if unsound is not None:
        log.warning("對齊找到畫面但數字窗不健全，不採用（縮放 %.2f 分數 %.2f）",
                    unsound.scale or 0, unsound.score or 0)
        return AlignResult(False, unsound.dx, unsound.dy, unsound.scale, unsound.score,
                           "bad_window", unsound.method, unsound.inliers, unsound.homography,
                           unsound.quad, unsound.origin)
    found = best_fail
    if best_template is not None and (found is None or (best_template.score or 0) >= (found.score or 0)):
        return best_template
    return found if found is not None else (best_template or AlignResult(False, None, None, None, 0.0, "low_score", "none"))


def transform_layout(layout: DigitLayout, origin: tuple[int, int], dx: int, dy: int, scale: float) -> DigitLayout:
    """以參考塊左上角為原點縮放，再平移。dx, dy 是該角的位移。"""
    x0, y0 = origin
    mx, my = x0 + dx, y0 + dy

    def px(x: float) -> int:
        return int(round(mx + scale * (x - x0)))

    def py(y: float) -> int:
        return int(round(my + scale * (y - y0)))

    return replace(layout,
                   centers_x=tuple(px(x) for x in layout.centers_x),
                   top=py(layout.top), bottom=py(layout.bottom),
                   half_width=max(1, int(round(layout.half_width * scale))),
                   search_margin=max(0, int(round(layout.search_margin * scale))))


def transform_decimal(layout: DecimalLayout | None, origin: tuple[int, int], dx: int, dy: int,
                      scale: float) -> DecimalLayout | None:
    if layout is None or (dx == 0 and dy == 0 and abs(scale - 1) < 1e-3):
        return layout
    x0, y0 = origin
    mx, my = x0 + dx, y0 + dy

    def px(x: float) -> int:
        return int(round(mx + scale * (x - x0)))

    def py(y: float) -> int:
        return int(round(my + scale * (y - y0)))

    return replace(layout,
                   centers_x=tuple(px(x) for x in layout.centers_x),
                   top=py(layout.top), bottom=py(layout.bottom),
                   half_width=max(1, int(round(layout.half_width * scale))),
                   search_margin=max(0, int(round(layout.search_margin * scale))))


def shift_layout(layout: DigitLayout, dx: int, dy: int) -> DigitLayout:
    """只平移、不縮放。原點用 0，所以 dx, dy 就是每個點的位移。"""
    return transform_layout(layout, (0, 0), dx, dy, 1.0)


def shift_decimal(layout: DecimalLayout | None, dx: int, dy: int) -> DecimalLayout | None:
    if layout is None or (dx == 0 and dy == 0):
        return layout
    return transform_decimal(layout, (0, 0), dx, dy, 1.0)


def draw_debug(gray: np.ndarray, result: AlignResult, layout: DigitLayout,
               decimal: DecimalLayout | None, debug_path: Path, rectified_path: Path) -> None:
    """在畫面上畫出對到的四邊形（或縮放後的格子），並存拉正後的度數窗。"""
    if gray.ndim == 2:
        color = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    else:
        color = gray.copy()
    if result.quad:
        pts = np.array(result.quad, dtype=np.int32).reshape(-1, 1, 2)
        cv2.polylines(color, [pts], True, (40, 200, 40), 2)
    boxes = _debug_boxes(result, layout, decimal)
    for x0, y0, x1, y1 in boxes:
        cv2.rectangle(color, (x0, y0), (x1, y1), (0, 0, 220), 1)
    debug_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(debug_path), color)
    window = _rectified_window(gray, result)
    if window is not None and window.size:
        cv2.imwrite(str(rectified_path), window)


def _debug_boxes(result: AlignResult, layout: DigitLayout, decimal: DecimalLayout | None) -> list[tuple[int, int, int, int]]:
    if result.method == "homography" and result.homography is not None:
        try:
            H = np.linalg.inv(result.homography)
        except np.linalg.LinAlgError:
            return []
        boxes = []
        for lay in (layout, decimal):
            if lay is None:
                continue
            n = len(lay.centers_x)
            for i in range(n):
                if isinstance(lay, DigitLayout):
                    rect = lay.cell_box(i)
                else:
                    cx = lay.centers_x[i]
                    rect = (cx - lay.half_width, lay.top, cx + lay.half_width + 1, lay.bottom + 1)
                corners = [(rect[0], rect[1]), (rect[2], rect[1]), (rect[2], rect[3]), (rect[0], rect[3])]
                mapped = [_apply_h(H, x, y) for x, y in corners]
                xs = [p[0] for p in mapped]
                ys = [p[1] for p in mapped]
                boxes.append((int(round(min(xs))), int(round(min(ys))), int(round(max(xs))), int(round(max(ys)))))
        return boxes
    if result.method == "template" and result.origin and result.dx is not None and result.scale:
        lay = transform_layout(layout, (result.origin[0], result.origin[1]), result.dx, result.dy or 0, result.scale)
        boxes = [lay.cell_box(i) for i in range(len(lay.centers_x))]
        dec = transform_decimal(decimal, (result.origin[0], result.origin[1]), result.dx, result.dy or 0, result.scale)
        if dec is not None:
            for cx in dec.centers_x:
                boxes.append((cx - dec.half_width, dec.top, cx + dec.half_width + 1, dec.bottom + 1))
        return boxes
    return []


def _rectified_window(gray: np.ndarray, result: AlignResult) -> np.ndarray | None:
    if result.origin is None:
        return None
    x0, y0, x1, y1 = result.origin
    if result.method == "homography" and result.homography is not None:
        warped = rectify(gray, result.homography)
        return warped[y0:y1, x0:x1]
    if result.method == "template" and result.dx is not None and result.scale:
        mx, my = int(round(x0 + result.dx)), int(round(y0 + (result.dy or 0)))
        tw, th = max(1, x1 - x0), max(1, y1 - y0)
        sw, sh = max(8, int(round(tw * result.scale))), max(8, int(round(th * result.scale)))
        h, w = gray.shape[:2]
        crop = gray[max(0, my):min(h, my + sh), max(0, mx):min(w, mx + sw)]
        if crop.size == 0:
            return None
        return cv2.resize(crop, (tw, th), interpolation=cv2.INTER_CUBIC)
    return None


STATE_NAME = "align_state.json"
REALIGN_AFTER = 3  # 沿用參數連續這麼多次連整數都讀不出來，才重跑自動對齊


def state_path(data_dir: Path) -> Path:
    return data_dir / STATE_NAME


def load_align_state(data_dir: Path) -> dict | None:
    path = state_path(data_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not data.get("method"):
        return None
    data["fail_streak"] = int(data.get("fail_streak") or 0)
    return data


def save_align_state(data_dir: Path, result: AlignResult, fail_streak: int, mode: str) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "method": result.method,
        "dx": result.dx,
        "dy": result.dy,
        "scale": result.scale,
        "score": result.score,
        "inliers": result.inliers,
        "reason": result.reason,
        "applied": result.applied,
        "origin": list(result.origin) if result.origin else None,
        "homography": None if result.homography is None else result.homography.tolist(),
        "fail_streak": int(fail_streak),
        "mode": mode,
    }
    tmp = state_path(data_dir).with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(state_path(data_dir))


def result_from_state(state: dict) -> AlignResult:
    H = None
    if state.get("homography"):
        H = np.array(state["homography"], dtype=np.float64)
    origin = tuple(state["origin"]) if state.get("origin") else None
    return AlignResult(
        bool(state.get("applied", True)),
        state.get("dx"), state.get("dy"), state.get("scale"), state.get("score"),
        state.get("reason") or "", state.get("method") or "none",
        state.get("inliers"), H, None, origin,
    )


def bump_fail_streak(data_dir: Path, state: dict | None) -> int:
    streak = int((state or {}).get("fail_streak") or 0) + 1
    if state:
        result = result_from_state(state)
        save_align_state(data_dir, result, streak, state.get("mode") or "沿用對齊")
    else:
        data_dir.mkdir(parents=True, exist_ok=True)
        path = state_path(data_dir)
        payload = {"method": "none", "applied": False, "fail_streak": streak, "mode": "沿用對齊"}
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return streak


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
