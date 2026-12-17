"""本地 OCR 交叉檢查：和 OpenCV 樣本比對並行，不取代它。

整數是黑底白字的機械輪盤。把對齊後的整數窗切成一條、反相、放大、二值化，
再用 Tesseract（數字白名單、關掉字典）讀，取每個字的信心。
整條先用單行模式：夜視紅外在單字模式會把 5 的缺口黏成 8，日間會把 3 切成兩個字。
單行沒湊滿每一位，才退回單字模式（放大裁切的整數窗仍是單字模式才讀得準）。
小數是暗紅底暗紅字，同一套在 2026-12-17 的日間畫面和既有小數樣本上都不可靠，
所以 `[ocr] decimals` 預設關閉；打開之後才會拿來補或核對小數。

OCR 有任何 `?`，或四位沒有都達到否決信心，不能拿來否決模板。
兩邊都有高信心但數字不同，這筆才不採用。

完全離線。容器裡要有 `tesseract-ocr`（eng）和 `tesserocr`。
找不到引擎時這次略過，樣本比對照舊。
"""

import logging
import os
from dataclasses import dataclass, replace
from pathlib import Path

import cv2
import numpy as np

from .config import DigitLayout, OcrSettings
from .decimals import DecimalReading
from .digits import DigitMatch, Reading

log = logging.getLogger("gas_bot")

_NOISE_FLOOR = 40.0  # 低於這個的字當雜訊丟掉，不拿來跟模板衝突
_warned = False


@dataclass(frozen=True)
class OcrSymbol:
    char: str
    confidence: float
    x0: int
    x1: int

    @property
    def center(self) -> float:
        return (self.x0 + self.x1) / 2


@dataclass(frozen=True)
class OcrDigit:
    digit: int | None
    confidence: float


@dataclass(frozen=True)
class Prepared:
    image: np.ndarray
    border: int


@dataclass(frozen=True)
class OcrLine:
    digits: tuple[OcrDigit, ...]
    raw: str


@dataclass(frozen=True)
class Reconciliation:
    """整數交叉檢查的結論。digits 是採用後的每一位（沒有把握的是 None）。"""

    action: str  # skip / template / agree / rescue / conflict
    digits: tuple[int | None, ...]
    filled: tuple[bool, ...]   # 這一位是 OCR 補上的
    confidences: tuple[float, ...]
    note: str


def tessdata_dir() -> str | None:
    """eng.traineddata 所在的資料夾。Debian / Ubuntu / Homebrew 都找過。"""
    env = os.environ.get("TESSDATA_PREFIX", "").strip()
    candidates: list[str] = []
    if env:
        candidates.extend([env, str(Path(env) / "tessdata")])
    candidates.extend([
        "/usr/share/tesseract-ocr/5/tessdata",
        "/usr/share/tesseract-ocr/4.00/tessdata",
        "/usr/share/tessdata",
        "/usr/local/share/tessdata",
        "/opt/homebrew/share/tessdata",
    ])
    for folder in candidates:
        if Path(folder, "eng.traineddata").is_file():
            return folder
    return None


def preprocess_counter(gray: np.ndarray, scale: int = 4, border: int = 30) -> Prepared:
    """白字黑底（或反過來）拉成黑字白底，放大後二值化，四周留白邊。

    Tesseract 對這種輪盤字要看一整條、而且要黑字白底；單格小圖幾乎認不出來。
    """
    if gray is None or gray.size == 0:
        blank = np.full((border * 2 + 8, border * 2 + 8), 255, np.uint8)
        return Prepared(blank, border)
    img = cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY) if gray.ndim == 3 else gray
    img = cv2.normalize(img, None, 0, 255, cv2.NORM_MINMAX)
    if float(img.mean()) < 140:
        img = cv2.bitwise_not(img)
    h = max(1, img.shape[0])
    used = max(2, int(scale))
    if h * used < 100:
        used = min(8, max(used, int(round(100 / h))))
    big = cv2.resize(img, None, fx=used, fy=used, interpolation=cv2.INTER_CUBIC)
    blur = cv2.GaussianBlur(big, (3, 3), 0)
    _, th = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if float(th.mean()) < 127:
        th = cv2.bitwise_not(th)
    padded = cv2.copyMakeBorder(th, border, border, border, border, cv2.BORDER_CONSTANT, value=255)
    return Prepared(padded, border)


def _empty_digits(n: int) -> tuple[OcrDigit, ...]:
    return tuple(OcrDigit(None, 0.0) for _ in range(n))


def assign_symbols(symbols: list[OcrSymbol], n: int, content_x0: int, content_x1: int,
                   min_confidence: float) -> tuple[OcrDigit, ...]:
    """把認到的字放回 n 個格子。

    剛好 n 個、而且每個都夠有把握：由左到右對上。
    否則用字的中心落在哪一格。一格不是剛好一個有把握的字，那一格就是不確定。
    信心低於 min_confidence 的字先丟掉（輪盤外框常被看成一個很低分的 0）。
    """
    if n <= 0:
        return ()
    usable = [s for s in symbols if s.char.isdigit() and s.confidence >= min_confidence]
    if len(usable) == n:
        usable.sort(key=lambda s: s.x0)
        return tuple(OcrDigit(int(s.char), s.confidence) for s in usable)
    width = max(1, content_x1 - content_x0)
    out: list[OcrDigit] = []
    for i in range(n):
        a = content_x0 + i * width / n
        b = content_x0 + (i + 1) * width / n
        inside = [s for s in usable if a <= s.center < b]
        if len(inside) == 1:
            out.append(OcrDigit(int(inside[0].char), inside[0].confidence))
        else:
            out.append(OcrDigit(None, 0.0))
    return tuple(out)


def _tesseract_symbols(image: np.ndarray, psm) -> list[OcrSymbol]:
    data = tessdata_dir()
    if data is None:
        raise RuntimeError("找不到 Tesseract 語料（eng.traineddata）")
    from PIL import Image
    from tesserocr import OEM, PyTessBaseAPI, RIL

    pil = Image.fromarray(image)
    with PyTessBaseAPI(path=data, oem=OEM.LSTM_ONLY, psm=psm, lang="eng") as api:
        api.SetVariable("tessedit_char_whitelist", "0123456789")
        api.SetVariable("load_system_dawg", "0")
        api.SetVariable("load_freq_dawg", "0")
        api.SetVariable("classify_bln_numeric_mode", "1")
        api.SetImage(pil)
        api.Recognize()
        it = api.GetIterator()
        found: list[OcrSymbol] = []
        if it is None:
            return found
        it.Begin()
        while True:
            char, conf, box = "", -1.0, None
            try:
                char = it.GetUTF8Text(RIL.SYMBOL) or ""
                conf = float(it.Confidence(RIL.SYMBOL))
                box = it.BoundingBox(RIL.SYMBOL)
            except RuntimeError:
                pass
            if char and box is not None and conf >= _NOISE_FLOOR:
                found.append(OcrSymbol(char, conf, int(box[0]), int(box[2])))
            try:
                if not it.Next(RIL.SYMBOL):
                    break
            except RuntimeError:
                break
        return found


def _engine_missing(message: str) -> None:
    global _warned
    if not _warned:
        log.warning("%s，這次略過 OCR 交叉檢查", message)
        _warned = True


def _line_from(prepared: Prepared, symbols: list[OcrSymbol], n: int, min_confidence: float) -> OcrLine:
    h, w = prepared.image.shape[:2]
    digits = assign_symbols(symbols, n, prepared.border, w - prepared.border, min_confidence)
    raw = "".join(s.char for s in symbols)
    return OcrLine(digits, raw)


def _complete(line: OcrLine) -> bool:
    return bool(line.digits) and all(d.digit is not None for d in line.digits)


def _symbols(image: np.ndarray, psm) -> list[OcrSymbol] | None:
    try:
        return _tesseract_symbols(image, psm)
    except Exception as exc:
        log.warning("OCR 這次沒讀成：%s", exc)
        return None


def recognize_counter(gray: np.ndarray, n: int, settings: OcrSettings) -> OcrLine:
    """讀一條整數窗。引擎不在或畫面沒有筆畫時，每一位都是不確定。

    兩位以上先用單行模式（PSM 7）。2026-12-16 夜視整數窗在單字模式（PSM 8）
    把 5 讀成 8；2026-12-17 日間則多切出一個 5，對位後中間變成 `?`。
    單行湊滿 n 位就用。湊不滿（放大後的整數樣本、單格小數）再試單字模式。
    逐格單字幾乎認不出機械輪盤，所以不對每一位各跑一次。
    """
    if n <= 0:
        return OcrLine((), "")
    prepared = preprocess_counter(gray, settings.scale)
    ink = float((prepared.image < 128).mean())
    if ink < 0.005:
        return OcrLine(_empty_digits(n), "")
    if tessdata_dir() is None:
        _engine_missing("找不到 Tesseract 語料")
        return OcrLine(_empty_digits(n), "")
    try:
        import tesserocr  # noqa: F401
        from tesserocr import PSM
    except ImportError:
        _engine_missing("沒有安裝 tesserocr")
        return OcrLine(_empty_digits(n), "")
    modes = (PSM.SINGLE_LINE, PSM.SINGLE_WORD) if n >= 2 else (PSM.SINGLE_WORD,)
    best = OcrLine(_empty_digits(n), "")
    for psm in modes:
        symbols = _symbols(prepared.image, psm)
        if symbols is None:
            continue
        line = _line_from(prepared, symbols, n, settings.min_confidence)
        if _complete(line):
            return line
        best = line
    return best


def recognize_one(gray: np.ndarray, settings: OcrSettings) -> OcrDigit:
    """一位數字（小數格）。不是剛好一個有把握的數字就當不確定。"""
    line = recognize_counter(gray, 1, settings)
    return line.digits[0] if line.digits else OcrDigit(None, 0.0)


def _text(digits: list[int | None], known: list[bool]) -> str:
    return "".join(str(d) if ok and d is not None else "?" for d, ok in zip(digits, known))


def reconcile_integer(template: list[tuple[int | None, bool]],
                      ocr: list[OcrDigit],
                      veto_confidence: float = 90.0) -> Reconciliation:
    """模板 (數字, 有沒有把握) 和 OCR 逐位對過。

    - 兩邊都有把握且相同 → agree
    - 模板不確定、OCR 四位都讀到、而且沒有跟模板有把握的位數打架 → rescue
    - OCR 有 `?`，或沒有四位都達到 veto_confidence → 不可靠，不否決、也不拿來補。
      跟模板打架時把差異寫進備註，呼叫端仍用樣本比對
    - OCR 四位都達到 veto_confidence，且同一位和模板不同 → conflict，這筆整數不採用
    """
    n = len(template)
    if len(ocr) != n:
        ocr = list(ocr) + [OcrDigit(None, 0.0)] * n
        ocr = ocr[:n]
    t_digits = [d if ok else None for d, ok in template]
    t_known = [bool(ok and d is not None) for d, ok in template]
    o_digits = [d.digit for d in ocr]
    o_known = [d.digit is not None for d in ocr]
    confidences = tuple(d.confidence for d in ocr)
    kept = Reconciliation("template", tuple(t_digits), tuple(False for _ in range(n)), confidences, "")
    conflicts = [i for i in range(n) if t_known[i] and o_known[i] and t_digits[i] != o_digits[i]]
    ocr_complete = all(o_known)
    # 缺任何一位時那一格信心是 0，進不了「四位都夠高」。
    ocr_sure = ocr_complete and all(c >= veto_confidence for c in confidences)
    if conflicts:
        where = "、".join(str(i + 1) for i in conflicts)
        tmpl_text = _text(t_digits, t_known)
        ocr_text = _text(o_digits, o_known)
        if ocr_sure:
            note = f"模板 {tmpl_text} 與 OCR {ocr_text} 不一致（第 {where} 位），這筆不採用"
            return Reconciliation("conflict", tuple(t_digits), tuple(False for _ in range(n)), confidences, note)
        if not ocr_complete:
            note = f"OCR 沒讀完整（{ocr_text}），不否決模板 {tmpl_text}"
        else:
            note = (f"模板 {tmpl_text} 與 OCR {ocr_text} 不一致（第 {where} 位），"
                    f"OCR 信心不足，維持模板")
        return replace(kept, note=note)
    if all(t_known) and ocr_complete:
        return Reconciliation("agree", tuple(t_digits), tuple(False for _ in range(n)), confidences,
                              "模板與 OCR 一致")
    # 有 ? 的 OCR 對位不可靠（夜視會把 5 落到 3 的格子），不用來補模板的空位。
    gaps = [i for i in range(n) if not t_known[i]]
    if ocr_complete and gaps and all(o_known[i] for i in gaps):
        filled_digits = [t_digits[i] if t_known[i] else o_digits[i] for i in range(n)]
        filled = tuple(not t_known[i] for i in range(n))
        note = (f"OCR 協助補上不確定的位數（模板 {_text(t_digits, t_known)}，"
                f"OCR {_text(o_digits, o_known)}）")
        return Reconciliation("rescue", tuple(filled_digits), filled, confidences, note)
    return kept


def template_pairs(reading: Reading, min_score: float, min_margin: float,
                   relaxed_score: float, relaxed_margin: float) -> list[tuple[int | None, bool]]:
    pairs = []
    for i, m in enumerate(reading.matches):
        ok = reading.confident(i, min_score, min_margin, relaxed_score, relaxed_margin)
        pairs.append((m.digit if ok else None, ok))
    return pairs


def cross_check_integers(reading: Reading, band: np.ndarray, settings: OcrSettings,
                         min_score: float, min_margin: float,
                         relaxed_score: float, relaxed_margin: float,
                         recognize=None) -> Reconciliation:
    """樣本比對已經跑完之後呼叫。settings.enabled 為 false 時完全不跑 OCR。"""
    n = len(reading.matches)
    if not settings.enabled:
        return Reconciliation("skip", tuple(None for _ in range(n)), tuple(False for _ in range(n)),
                              tuple(0.0 for _ in range(n)), "")
    fn = recognize or recognize_counter
    try:
        line = fn(band, n, settings)
    except Exception:
        log.warning("OCR 交叉檢查失敗", exc_info=True)
        line = OcrLine(_empty_digits(n), "")
    pairs = template_pairs(reading, min_score, min_margin, relaxed_score, relaxed_margin)
    return reconcile_integer(pairs, list(line.digits), veto_confidence=settings.veto_confidence)


def apply_integer_rescue(reading: Reading, recon: Reconciliation) -> Reading:
    """rescue 才改格子。其他結論維持樣本比對的結果。"""
    if recon.action != "rescue":
        return reading
    matches = []
    for i, m in enumerate(reading.matches):
        if recon.filled[i] and recon.digits[i] is not None:
            matches.append(replace(m, digit=recon.digits[i], source="ocr",
                                   ocr_confidence=recon.confidences[i]))
        else:
            matches.append(m)
    return Reading(matches, reading.rotated)


def integer_band(gray: np.ndarray, layout: DigitLayout, pad: int = 3) -> np.ndarray:
    """對齊後的整數窗（不含小數）。和樣本比對用同一組格子，再往外留幾個像素避免切到筆畫。"""
    if not layout.centers_x or gray.size == 0:
        return gray[:0, :0]
    x0, y0, _, _ = layout.cell_box(0)
    _, _, x1, y1 = layout.cell_box(len(layout.centers_x) - 1)
    x0, y0, x1, y1 = x0 - pad, y0 - pad, x1 + pad, y1 + pad
    h, w = gray.shape[:2]
    return gray[max(0, y0):min(y1, h), max(0, x0):min(x1, w)]


def reconcile_decimals(template_text: str, ocr: list[OcrDigit]) -> tuple[str, str, tuple[bool, ...]]:
    """小數逐位對過。回傳 (新的文字, 備註, 哪些位是 OCR 補的)。

    跟有把握的模板位數衝突時，小數維持模板，不把整數讀數一起作廢。
    只從左邊連續補：第 1 位仍是 ? 時不去填第 2 位。
    """
    n = len(template_text)
    chars = list(template_text)
    ocr = list(ocr) + [OcrDigit(None, 0.0)] * n
    conflicts = [i for i in range(n)
                 if chars[i].isdigit() and ocr[i].digit is not None and int(chars[i]) != ocr[i].digit]
    if conflicts:
        where = "、".join(str(i + 1) for i in conflicts)
        got = "".join(str(ocr[i].digit) if ocr[i].digit is not None else "?" for i in range(n))
        return template_text, f"小數模板 {template_text} 與 OCR {got} 不一致（第 {where} 位），不採用 OCR", tuple(False for _ in range(n))
    filled = [False] * n
    for i in range(n):
        if chars[i] != "?":
            continue
        if ocr[i].digit is None or not all(c.isdigit() for c in chars[:i]):
            break
        chars[i] = str(ocr[i].digit)
        filled[i] = True
    text = "".join(chars)
    if any(filled):
        return text, f"小數 OCR 協助（模板 {template_text}，OCR {text}）", tuple(filled)
    if template_text and "?" not in template_text and all(
            ocr[i].digit is not None and int(template_text[i]) == ocr[i].digit for i in range(n)):
        return template_text, "小數模板與 OCR 一致", tuple(False for _ in range(n))
    return template_text, "", tuple(False for _ in range(n))


def cross_check_decimals(dec: DecimalReading, settings: OcrSettings,
                         recognize=None) -> tuple[DecimalReading, str]:
    """小數 OCR。預設關閉；打開之後才跑，而且衝突不會改掉整數。"""
    if not settings.enabled or not settings.decimals:
        return dec, ""
    fn = recognize or recognize_one
    try:
        ocr_digits = [fn(cell, settings) for cell in dec.cells]
    except Exception:
        log.warning("小數 OCR 失敗", exc_info=True)
        return dec, ""
    text, note, filled = reconcile_decimals(dec.text, ocr_digits)
    if not any(filled):
        return dec, note
    matches: list[DigitMatch] = []
    for i, m in enumerate(dec.matches):
        if filled[i]:
            matches.append(replace(m, digit=int(text[i]), source="ocr",
                                   ocr_confidence=ocr_digits[i].confidence))
        else:
            matches.append(m)
    return DecimalReading(matches, dec.cells, dec.search, dec.layout), note
