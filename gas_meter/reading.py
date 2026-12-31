"""讀一次度數：截圖 → 整數比對（並行本機 OCR；有 ? 且 OCR 沒補上時自動推算、學新數字）→ 小數比對 → 合理性檢查 → 記錄。
命令列、排程、儀表板共用。"""

import logging
import math
import shutil
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from . import check, learn, sanity
from .capture import CaptureError, full_path, grab_frame, with_stream
from .config import Config
from .decimals import DecimalReading, counter_crop, decimal_templates, read_decimals, save_cells
from .digits import Reading, Templates, load_gray, oriented, read_digits, resolve_consecutive
from .ocr import apply_integer_rescue, cross_check_decimals, cross_check_integers, integer_band
from .storage import Record, all_records, append_record, last_ok_record, records_after, set_status

log = logging.getLogger("gas_bot")


@dataclass
class Outcome:
    status: str                 # ok / pending / suspect / misaligned / unknown_digit / rejected / capture_failed
    time: datetime
    value: int | None = None    # 整數度數（ok / pending / rejected 時有值）
    text: str = ""              # 例如 '153?'
    last: Record | None = None  # 這次之前最後一筆確認的紀錄
    image: Path | None = None   # 這次的截圖
    problem: str = ""           # 失敗或待確認的原因
    reading: Reading | None = None
    decimals: str = ""          # 讀到的小數，例如 '46'、'4'、''
    decimal_reading: DecimalReading | None = None
    note: str = ""              # 額外說明（例如「小數不採用」）
    record_id: int | None = None
    align: object | None = None  # AlignResult；沒有對齊時是 None

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @property
    def display(self) -> str:
        """1533.46 / 1533.4 / 1533 / 1533.??"""
        if self.value is None:
            return ""
        return f"{self.value}.{self.decimals}" if self.decimals else str(self.value)

    def decimals_unknown(self) -> bool:
        """小數沒讀全（?? 或 4?）。這種讀數只拿整數來比。"""
        return "?" in (self.decimals or "")

    @property
    def number(self) -> float | None:
        """含小數的度數。小數不明時只回整數，不對 '??' 做 int()。"""
        if self.value is None:
            return None
        if not self.decimals or self.decimals_unknown():
            return float(self.value)
        return self.value + int(self.decimals) / 10 ** len(self.decimals)


def format_success_line(out: Outcome) -> str:
    """命令列成功時印的那一行。小數不明只比整數，不對 '??' 做 int()。"""
    last = out.last.number if out.last else None
    note = f"（{out.note}）" if out.note else ""
    if out.decimals_unknown():
        base = None if last is None else int(last)
        diff = "" if base is None or out.value is None else f"（比上次 +{out.value - base}）"
        label = f"{out.display}（小數不明）"
    else:
        diff = "" if last is None or out.number is None else f"（比上次 +{out.number - last:.2f}）"
        label = out.display
    return f"✅ 度數：{label} m³ {diff}{note}"


_capture_lock = threading.Lock()  # 儀表板按鈕和每日排程不要同時開兩條串流


def take_reading(cfg: Config, image: Path | None = None, save: bool = True,
                 retries: int | None = None, source: str = "cli") -> Outcome:
    """image 為 None 時從攝影機截圖。retries 可覆蓋 config 的重試次數。
    source 記錄是誰觸發的：schedule / cli / dashboard / boost（連續讀取）/ learn。"""
    with _capture_lock:
        return _take_reading(cfg, image, save, retries, source)


def _rectified_full(image: Path, homography: np.ndarray) -> np.ndarray | None:
    """小數用的原始解析度畫面，用同一組單應拉回參考座標。"""
    from .align import rectify
    full = full_path(image)
    src = full if full.exists() else image
    img = cv2.imread(str(src))
    if img is None:
        return None
    return rectify(img, homography)


def _decimal_part(cfg: Config, image: Path, reading: Reading, decimal_layout,
                  prepared: np.ndarray | None = None) -> DecimalReading | None:
    if decimal_layout is None:
        return None
    if prepared is not None:
        img = prepared
    else:
        full = full_path(image)
        src = full if full.exists() else image
        img = cv2.imread(str(src))
    if img is None:
        return None
    try:
        return read_decimals(img, decimal_layout, decimal_templates(cfg.templates_dir), reading.rotated)
    except Exception as e:  # 小數讀不到不影響整數
        log.warning("小數辨識失敗：%s", e)
        return None


def _take_reading(cfg: Config, image: Path | None, save: bool, retries: int | None,
                  source: str) -> Outcome:
    now = datetime.now()
    ts = now.isoformat(timespec="seconds")
    last = last_ok_record(cfg.data_dir)

    def record(rec: Record) -> int | None:
        if not save:
            return None
        rec.source = source
        return append_record(cfg.data_dir, rec)

    def keep(src: Path, folder: str) -> Path:
        if not save:
            return src
        dst = cfg.data_dir / folder / f"{now:%Y%m%d_%H%M%S}.jpg"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return dst

    # 1. 截圖（多張取中位數，原始解析度另存一張給小數用）
    if image is None:
        try:
            streams = [cfg.stream] + ([cfg.fallback_stream] if cfg.fallback_stream not in ("", cfg.stream) else [])
            image = grab_frame([with_stream(cfg.rtsp_url, s) for s in streams], cfg.data_dir / "latest.jpg",
                               cfg.timeout_sec, cfg.retries if retries is None else retries, cfg.frames,
                               cfg.warmup_frames)
        except CaptureError as e:
            problem = str(e).splitlines()[-1]
            rec_id = record(Record(ts, None, "capture_failed", problem))
            return Outcome("capture_failed", now, last=last, problem=str(e), record_id=rec_id)

    # 2. 對齊（沒有參考圖就跳過），再整數逐位比對
    gray = load_gray(image)
    if gray.shape[1] != 1280 or gray.shape[0] != 720:
        gray = cv2.resize(gray, (1280, 720), interpolation=cv2.INTER_AREA)
    from .align import align_frame, alert_misaligned, rectify, transform_decimal, transform_layout
    aligned = align_frame(gray, cfg.templates_dir)
    layout = cfg.layout
    decimal_layout = cfg.decimal
    work = gray
    digit_scale = 1.0
    decimal_image = None
    if aligned.applied and aligned.method == "homography" and aligned.homography is not None:
        work = rectify(gray, aligned.homography)
        decimal_image = _rectified_full(image, aligned.homography)
        log.info("對齊（單應）：dx=%+d dy=%+d 縮放 %.2f 分數 %.2f 內點 %s",
                 aligned.dx or 0, aligned.dy or 0, aligned.scale or 1, aligned.score or 0, aligned.inliers)
    elif aligned.applied and aligned.method == "template" and aligned.origin and aligned.dx is not None:
        origin = (aligned.origin[0], aligned.origin[1])
        digit_scale = aligned.scale or 1.0
        layout = transform_layout(cfg.layout, origin, aligned.dx, aligned.dy or 0, digit_scale)
        decimal_layout = transform_decimal(cfg.decimal, origin, aligned.dx, aligned.dy or 0, digit_scale)
        log.info("對齊（模板）：dx=%+d dy=%+d 縮放 %.2f 分數 %.2f",
                 aligned.dx, aligned.dy or 0, digit_scale, aligned.score or 0)
    elif aligned.reason == "low_score":
        log.warning("對齊分數 %.2f 太低（%s），改用原本的格子", aligned.score or 0, aligned.method)
    elif aligned.reason == "max_shift":
        log.warning("對齊位移 %+d,%+d 超出搜尋範圍，改用原本的格子", aligned.dx or 0, aligned.dy or 0)

    def stamp(rec: Record) -> Record:
        if aligned.score is None:
            return rec
        rec.align_dx, rec.align_dy, rec.align_score = aligned.dx, aligned.dy, aligned.score
        rec.align_scale = aligned.scale
        rec.align_inliers = aligned.inliers
        rec.align_method = None if aligned.method in ("", "none") else aligned.method
        return rec

    def save_strip(dec: DecimalReading | None) -> str:
        """存小數格和整排機械輪的放大圖，回傳檔名前綴。整數沒讀出來也要存，
        不然儀表板的放大圖會停在更早那次，跟最新截圖對不上。"""
        if dec is None or not save:
            return ""
        strip = counter_crop(oriented(work, reading), layout, decimal_layout)
        return save_cells(dec, cfg.data_dir / "decimal_cells", f"{now:%Y%m%d_%H%M%S}", strip_override=strip)

    templates = Templates(cfg.templates_dir)
    reading = read_digits(work, layout, templates, digit_scale)
    reading = resolve_consecutive(reading, None if last is None else last.reading, cfg.max_increase,
                                  cfg.min_score, cfg.min_margin, cfg.relaxed_min_score, cfg.relaxed_min_margin)
    text = reading.text(cfg.min_score, cfg.min_margin, cfg.relaxed_min_score, cfg.relaxed_min_margin)
    value = reading.value(cfg.min_score, cfg.min_margin, cfg.relaxed_min_score, cfg.relaxed_min_margin)
    # 樣本比對和本地 OCR 並行。對齊失敗時格子不在數字上，不讓 OCR 用錯的窗去補。
    ocr_note = ""
    if cfg.ocr.enabled and aligned.reason not in ("low_score", "max_shift"):
        recon = cross_check_integers(
            reading, integer_band(oriented(work, reading), layout), cfg.ocr,
            cfg.min_score, cfg.min_margin, cfg.relaxed_min_score, cfg.relaxed_min_margin)
        if recon.action == "conflict":
            saved = keep(image, "unknown")
            problem = recon.note
            unknown = stamp(Record(ts, None, "unknown_digit", problem, str(saved)))
            unknown.digits_detail = digits_detail_json(reading)
            unknown.cells = save_strip(_decimal_part(cfg, image, reading, decimal_layout, decimal_image))
            rec_id = record(unknown)
            log.warning("OCR 交叉檢查：%s", problem)
            return Outcome("unknown_digit", now, text=text, last=last, image=saved, reading=reading,
                           problem=problem, note=problem, record_id=rec_id, align=aligned)
        if recon.action == "rescue":
            reading = apply_integer_rescue(reading, recon)
            text = reading.text(cfg.min_score, cfg.min_margin, cfg.relaxed_min_score, cfg.relaxed_min_margin)
            value = reading.value(cfg.min_score, cfg.min_margin, cfg.relaxed_min_score, cfg.relaxed_min_margin)
        # agree、rescue，以及「OCR 沒讀完整 / 信心不足」都不否決，備註照寫。
        if recon.note:
            ocr_note = recon.note
            log.info("OCR 交叉檢查：%s", recon.note)
    history = all_records(cfg.data_dir)
    caps = check.caps_from(history, cfg.check)
    inferred: learn.Inference | None = None
    dec = _decimal_part(cfg, image, reading, decimal_layout, decimal_image)
    if last is not None and last.number is not None and aligned.reason not in ("low_score", "max_shift"):
        # 2a. 整數看不清楚或不合理 → 用上一筆度數和這次的小數推
        t_last = datetime.fromisoformat(last.time)
        inferred = learn.from_previous(
            oriented(work, reading), reading, layout, templates, cfg.min_score, cfg.min_margin,
            cfg.relaxed_min_score, cfg.relaxed_min_margin, dec.text if dec else "", last.number,
            max(0.0, (now - t_last).total_seconds() / 3600), check.allowed(t_last, now, caps, cfg.check), digit_scale)
        if inferred is not None:
            value = inferred.value
            if not cfg.learn.enabled:
                inferred.teach = []
    if value is None and cfg.learn.enabled and last is not None and last.reading is not None:
        # 2b. 有 ? → 用上次確認的度數推算（見 learn.py）
        t_last = datetime.fromisoformat(last.time)
        upper = min(math.floor(check.high(last) + check.allowed(t_last, now, caps, cfg.check)),
                    last.reading + cfg.max_increase)
        inferred = learn.infer(oriented(work, reading), reading, layout, templates, cfg.min_score,
                               cfg.min_margin, last.reading, upper,
                               (now - t_last).total_seconds() / 3600, cfg.learn, digit_scale)
        value = inferred.value
    if value is None:
        saved = keep(image, "misaligned" if aligned.reason in ("low_score", "max_shift") else "unknown")
        if aligned.reason in ("low_score", "max_shift"):
            why = "對齊分數太低" if aligned.reason == "low_score" else "位移超出搜尋範圍"
            problem = f"攝影機可能被移動了（{why}）。請看截圖，必要時重設對齊參考或重新量格子。"
            missed = stamp(Record(ts, None, "misaligned", problem, str(saved)))
            rec_id = record(missed)
            if save:
                alert_misaligned(cfg.data_dir, now)
            return Outcome("misaligned", now, text=text, last=last, image=saved, reading=reading, problem=problem,
                           record_id=rec_id, align=aligned)
        hint = f"（{inferred.reason}）" if inferred and inferred.candidates else ""
        unknown = stamp(Record(ts, None, "unknown_digit", f"讀到 {text}{hint}", str(saved)))
        unknown.digits_detail = digits_detail_json(reading)
        unknown.cells = save_strip(dec)
        rec_id = record(unknown)
        return Outcome("unknown_digit", now, text=text, last=last, image=saved, reading=reading,
                       problem=f"有數字不確定：{text}{hint}", record_id=rec_id, align=aligned)

    # 3. 小數（只保留從左邊開始有把握的位數）。OCR 小數預設關。
    if dec is not None and cfg.ocr.enabled and cfg.ocr.decimals and aligned.reason not in ("low_score", "max_shift"):
        dec, dec_ocr_note = cross_check_decimals(dec, cfg.ocr)
        if dec_ocr_note:
            ocr_note = f"{ocr_note}；{dec_ocr_note}" if ocr_note else dec_ocr_note
            log.info("OCR 交叉檢查：%s", dec_ocr_note)
    stored_value, decimals = decimal_storage(value, dec)
    cells = save_strip(dec)

    # 4. 合理性檢查（和上一筆確認過的讀數比，依過去用量算出合理範圍）
    new = Record(ts, value, "", value=stored_value, decimals=decimals, cells=cells)
    verdict = check.judge(new, last, caps, cfg.check, cfg.max_increase)
    if verdict.drop_decimals:
        new.decimals, new.value = "", float(value)
    new.status = verdict.status
    # 小數讀不全（例如 `?0` / `??`）不當成 ok：圖表會倒退（1536.46 → 1536.0 → 1536.52）、
    # hero 的度數會出現「?」字樣。改存 unknown_digit，hero 沿用上次完整讀數、圖表略過這一點，
    # 使用者之後再按「編輯」補上正確小數。
    if new.status == "ok" and new.decimals and "?" in new.decimals:
        new.status = "unknown_digit"
        carried = f"小數 {new.decimals} 讀不全，沿用上次正確讀數"
        new.note = f"{new.note}；{carried}" if new.note else carried
    # 本來會存成 ok，但比上一筆倒退或增加太快 → 可疑。不自動學模板。
    suspect_reason = sanity.guard(new, last)
    template_scores = [m.score for m in reading.matches if getattr(m, "source", "") != "ocr"]
    score = f"min score {min(template_scores):.2f}" if template_scores else ""
    dec_note = f"小數 {dec.text}" if dec else ""
    learn_note = ""
    if inferred is not None:
        learn_note = f"畫面 {text}，{inferred.reason}"
        if new.status == "ok" and save and inferred.teach:
            # 通過合理性檢查、也沒有被標成可疑，才存成樣本；截圖留在 data/learned/ 方便事後檢查
            learn.teach(templates, oriented(work, reading), layout, inferred, f"{now:%Y%m%d_%H%M%S}", digit_scale)
            new.image = str(keep(image, "learned"))
            taught = "、".join(f"第 {i + 1} 位={d}" for i, d in inferred.teach)
            learn_note += f"；自動學會 {taught}"
            log.info("🧠 自動學會新樣本：%s（%s → %s，%s）", taught, text, value, inferred.reason)
    align_note = ""
    if aligned.applied and aligned.dx is not None and (aligned.dx or aligned.dy or abs((aligned.scale or 1) - 1) > 0.01):
        kind = "單應" if aligned.method == "homography" else "模板"
        align_note = f"對齊 {aligned.dx:+d},{aligned.dy:+d} ×{aligned.scale or 1:.2f} {kind}（{aligned.score:.2f}）"
    note = "；".join(x for x in (verdict.reason, ocr_note, learn_note, score, dec_note, align_note) if x)
    if note:
        new.note = f"{new.note}；{note}" if new.note else note
    new.digits_detail = digits_detail_json(reading)
    stamp(new)

    if new.status in ("rejected", "pending", "suspect", "unknown_digit") and not new.image:
        folder = {"rejected": "rejected", "pending": "pending", "suspect": "suspect",
                  "unknown_digit": "unknown"}[new.status]
        new.image = str(keep(image, folder))
    if suspect_reason:
        log.warning("讀數標成可疑：%s（%s）", new.display, suspect_reason)
    rec_id = record(new)
    if save and suspect_reason and source != "boost":  # 連續讀取會自己重拍、收尾時一起判斷，不用先發提醒
        sanity.alert_suspect(cfg.data_dir, now, new.display, suspect_reason)

    # 5. 之前待確認的讀數：看能不能被這次證實或推翻
    if save and new.status in ("ok", "pending"):
        pendings = [p for p in records_after(cfg.data_dir, last.time if last else None, ("pending",))
                    if p.id != rec_id]
        res = check.resolve(last, pendings, new, caps, cfg.check)
        for p in res.confirm:
            if p.id is None:
                continue
            written = set_status(cfg.data_dir, p.id, "ok", res.reason_confirm)
            if p is new:
                new.status = written
                if written == "ok":
                    verdict = check.Verdict("ok", res.reason_confirm)
            if written == "ok":
                log.info("✅ 待確認的讀數 %s（%s）%s", p.display, p.time, res.reason_confirm)
            else:
                log.warning("待確認的讀數 %s（%s）改成可疑，沒有升成成功", p.display, p.time)

    ok = new.status == "ok"
    problem = "" if ok else (suspect_reason or verdict.reason)
    shown = "；".join(x for x in ((verdict.reason if ok else problem), ocr_note) if x)
    out = Outcome(new.status, now, value, text, last, Path(new.image) if new.image else image,
                  problem, reading, new.decimals, dec, shown, rec_id, aligned)
    return out


def decimal_storage(integer: int, dec) -> tuple[float | None, str]:
    """小數有 ? 時不編成 .0：value 留 None，decimals 保留 '??' 或 '4?'。

    完全讀到才把小數加進 value。沒有小數讀數時，value 就是整數。
    """
    if dec is not None and "?" in dec.text:
        return None, dec.text
    decimals = dec.known if dec else ""
    extra = int(decimals) / 10 ** len(decimals) if decimals else 0.0
    return float(integer) + extra, decimals


def digits_detail_json(reading: Reading) -> str:
    """每一位的辨識結果，存進 readings.digits_detail。"""
    import json
    items = []
    for i, m in enumerate(reading.matches):
        item = {"pos": i + 1, "digit": m.digit, "score": round(float(m.score), 4)}
        source = getattr(m, "source", "") or ""
        if source == "ocr":
            item["source"] = "ocr"
            conf = float(getattr(m, "ocr_confidence", 0.0) or 0.0)
            if conf:
                item["ocr_confidence"] = round(conf, 1)
        items.append(item)
    return json.dumps(items, ensure_ascii=False)
