"""離線評估：用 NAS 資料集重跑現行辨識，報告整數／小數正確率、誤判、拒讀，並分成清楚誤判與半格。"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

import cv2

from .config import Config, load_config
from .digits import Templates, cut_cells, load_gray
from .learn import centered, reference_span
from .reading import take_reading
from .storage import Record

DAY_START, DAY_END = 7, 18  # 07:00–17:59 算白天


@dataclass
class Sample:
    path: Path
    time: datetime
    gt_int: int
    gt_dec: str
    rec_id: int | None
    source_status: str


@dataclass
class Trial:
    sample: Sample
    pred_int: int | None
    pred_dec: str
    status: str
    text: str
    kind: str          # clear / half
    period: str        # day / night
    rotated: bool
    align_wrong: bool
    note: str


def _parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace(" ", "T"))


def _stamp_from_name(path: Path) -> datetime | None:
    stem = path.stem
    for fmt in ("%Y%m%d_%H%M%S", "%Y%m%d_%H%M"):
        try:
            return datetime.strptime(stem[:15] if fmt.endswith("%S") else stem[:13], fmt)
        except ValueError:
            continue
    return None


def _period(t: datetime) -> str:
    return "day" if DAY_START <= t.hour < DAY_END else "night"


def load_eval_config(data_root: Path) -> Config:
    """data_root 是解開後的資料集：含 config/config.toml、templates/、data/。"""
    cfg_path = data_root / "config" / "config.toml"
    if not cfg_path.is_file():
        cfg_path = data_root / "config.toml"
    cfg = load_config(cfg_path, need_camera=False)
    return replace(cfg, data_dir=data_root / "data", templates_dir=data_root / "templates")


def _ok_timeline(db_path: Path) -> list[tuple[datetime, int, str, int]]:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    rows = list(con.execute(
        "SELECT id, time, reading, decimals, status, edited_at FROM readings "
        "WHERE reading IS NOT NULL AND (status = 'ok' OR edited_at IS NOT NULL) "
        "ORDER BY time, id"))
    con.close()
    out = []
    for r in rows:
        if r["reading"] is None:
            continue
        dec = r["decimals"] or ""
        if "?" in dec:
            dec = ""
        out.append((_parse_time(r["time"]), int(r["reading"]), dec, int(r["id"])))
    return out


def _gt_at(timeline: list[tuple[datetime, int, str, int]], t: datetime) -> tuple[int, str]:
    """用前後成功讀數推這張圖的整數；小數取時間最近且有完整小數的那筆。"""
    if not timeline:
        raise ValueError("資料庫沒有成功讀數，無法推真實答案")
    before = [x for x in timeline if x[0] <= t]
    after = [x for x in timeline if x[0] >= t]
    if before and after:
        b, a = before[-1], after[0]
        # 單調遞增：夾在兩筆相同整數之間就是那個整數；若剛好跨過進位，取較接近的時間
        if b[1] == a[1]:
            integer = b[1]
        elif abs((t - b[0]).total_seconds()) < abs((a[0] - t).total_seconds()):
            integer = b[1]
        else:
            integer = a[1]
    elif before:
        integer = before[-1][1]
    else:
        integer = after[0][1]
    dec = ""
    best = None
    for ts, reading, d, _id in timeline:
        if not d or reading != integer:
            continue
        gap = abs((ts - t).total_seconds())
        if best is None or gap < best[0]:
            best = (gap, d)
    if best and best[0] <= 20 * 60:
        dec = best[1]
    return integer, dec


def collect_samples(data_root: Path) -> list[Sample]:
    data = data_root / "data"
    db = data / "gas.db"
    timeline = _ok_timeline(db)
    by_name: dict[str, sqlite3.Row] = {}
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    for r in con.execute("SELECT id, time, status, reading, decimals, image, edited_at FROM readings"):
        if r["image"]:
            by_name[Path(r["image"]).name] = r
    con.close()

    paths: list[Path] = []
    for folder in ("unknown", "pending", "learned"):
        d = data / folder
        if d.is_dir():
            paths.extend(sorted(p for p in d.iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"}))
    latest = data / "latest.jpg"
    if latest.is_file():
        paths.append(latest)

    samples = []
    seen = set()
    for path in paths:
        if path.name in seen:
            continue
        seen.add(path.name)
        row = by_name.get(path.name)
        t = _parse_time(row["time"]) if row is not None else _stamp_from_name(path)
        if t is None:
            continue
        gt_int, gt_dec = _gt_at(timeline, t)
        if row is not None and row["reading"] is not None and (row["status"] == "ok" or row["edited_at"]):
            gt_int = int(row["reading"])
            if row["decimals"] and "?" not in row["decimals"]:
                gt_dec = row["decimals"]
        samples.append(Sample(path, t, gt_int, gt_dec, None if row is None else int(row["id"]),
                              "" if row is None else row["status"]))
    samples.sort(key=lambda s: (s.time, s.path.name))
    return samples


def _inspect_frame(cfg: Config, image: Path, rotated: bool, aligned=None) -> tuple[str, bool]:
    """回傳 (clear/half, 對齊錯)。對齊錯：實際拿去切的數字窗不像黑底整數輪。"""
    from .align import AlignResult, align_frame, apply_align, window_sanity

    gray = load_gray(image)
    if gray.shape[1] != 1280 or gray.shape[0] != 720:
        gray = cv2.resize(gray, (1280, 720), interpolation=cv2.INTER_AREA)
    if not isinstance(aligned, AlignResult):
        aligned = align_frame(gray, cfg.templates_dir, layout=cfg.layout, decimal=cfg.decimal)
    work, layout, decimal, scale = apply_align(gray, aligned, cfg.layout, cfg.decimal)
    if rotated:
        work = cv2.rotate(work, cv2.ROTATE_180)
    ok, _ = window_sanity(work, layout, decimal)
    templates = Templates(cfg.templates_dir)
    cells = cut_cells(work, layout, scale)
    ref = reference_span(templates)
    off = [i for i, cell in enumerate(cells) if ref is not None and not centered(cell, ref)]
    kind = "half" if off and set(off) <= {2, 3} and len(off) <= 2 and ok else "clear"
    return kind, (not ok)


def _last_before(timeline: list[tuple[datetime, int, str, int]], t: datetime) -> Record | None:
    prev = [x for x in timeline if x[0] < t]
    if not prev:
        return None
    ts, reading, dec, rec_id = prev[-1]
    value = reading + (int(dec) / 10 ** len(dec) if dec else 0.0)
    return Record(ts.isoformat(timespec="seconds"), reading, "ok", value=value, decimals=dec, id=rec_id)


def run_eval(data_root: Path, classify: bool = True) -> dict:
    import shutil
    import tempfile

    cfg = load_eval_config(data_root)
    samples = collect_samples(data_root)
    timeline = _ok_timeline(cfg.data_dir / "gas.db")
    trials: list[Trial] = []
    # 依時間順序跑，並把沿用對齊狀態寫在暫存 data/，不改資料集
    tmp = Path(tempfile.mkdtemp(prefix="gas_eval_"))
    shutil.copytree(cfg.data_dir, tmp / "data")
    cfg = replace(cfg, data_dir=tmp / "data")
    for sample in samples:
        last = _last_before(timeline, sample.time)
        out = take_reading(cfg, sample.path, save=False, source="eval", last=last, now=sample.time)
        # 只有會被當成讀到的整數才算預測；rejected / 讀不出來算拒讀，避免把已擋下的誤讀算成寫入
        pred_int = out.value if out.status in ("ok", "pending", "suspect") else None
        if pred_int is None and out.status == "unknown_digit" and out.value is not None:
            pred_int = out.value
        pred_dec = out.decimals or ""
        rotated = bool(out.reading and out.reading.rotated)
        kind, wrong = _inspect_frame(cfg, sample.path, rotated, out.align) if classify else ("clear", False)
        trials.append(Trial(
            sample, pred_int, pred_dec, out.status, out.text, kind, _period(sample.time),
            rotated, wrong, out.note or out.problem,
        ))
    return summarize(trials)


def _bucket() -> dict:
    return {"n": 0, "int_ok": 0, "int_wrong": 0, "int_reject": 0,
            "dec_n": 0, "dec_ok": 0, "dec_wrong": 0, "dec_reject": 0,
            "rotated": 0, "align_wrong": 0}


def _add(b: dict, trial: Trial) -> None:
    b["n"] += 1
    if trial.rotated:
        b["rotated"] += 1
    if trial.align_wrong:
        b["align_wrong"] += 1
    if trial.pred_int is None:
        b["int_reject"] += 1
    elif trial.pred_int == trial.sample.gt_int:
        b["int_ok"] += 1
    else:
        b["int_wrong"] += 1
    if trial.sample.gt_dec:
        b["dec_n"] += 1
        got = trial.pred_dec if trial.pred_dec and "?" not in trial.pred_dec else ""
        if not got:
            b["dec_reject"] += 1
        elif got == trial.sample.gt_dec or got[:len(trial.sample.gt_dec)] == trial.sample.gt_dec:
            b["dec_ok"] += 1
        else:
            # 小數會隨時間走，允許最後一位差 1（滾輪正在進）
            if (len(got) == len(trial.sample.gt_dec) and got[:-1] == trial.sample.gt_dec[:-1]
                    and abs(int(got[-1]) - int(trial.sample.gt_dec[-1])) <= 1):
                b["dec_ok"] += 1
            else:
                b["dec_wrong"] += 1


def summarize(trials: list[Trial]) -> dict:
    groups = {
        "all": _bucket(),
        "day": _bucket(),
        "night": _bucket(),
        "clear": _bucket(),
        "half": _bucket(),
        "clear_day": _bucket(),
        "clear_night": _bucket(),
        "half_day": _bucket(),
        "half_night": _bucket(),
    }
    mistakes = []
    rejects = []
    for t in trials:
        _add(groups["all"], t)
        _add(groups[t.period], t)
        _add(groups[t.kind], t)
        _add(groups[f"{t.kind}_{t.period}"], t)
        if t.pred_int is not None and t.pred_int != t.sample.gt_int:
            mistakes.append(t)
        elif t.pred_int is None:
            rejects.append(t)
    return {"groups": groups, "trials": trials, "mistakes": mistakes, "rejects": rejects}


def _pct(ok: int, n: int) -> str:
    return "—" if n == 0 else f"{100.0 * ok / n:.1f}%"


def format_report(result: dict) -> str:
    lines = ["瓦斯表離線評估", ""]
    header = f"{'分組':<12} {'張數':>4} {'整數正確':>8} {'誤判':>4} {'拒讀':>4} {'小數正確':>8} {'小數誤':>6} {'小數拒':>6} {'誤轉正':>6} {'對齊錯':>6}"
    lines.append(header)
    labels = [
        ("all", "全部"), ("day", "白天"), ("night", "夜間"),
        ("clear", "清楚(a)"), ("half", "半格(b)"),
        ("clear_day", "清楚白天"), ("clear_night", "清楚夜間"),
        ("half_day", "半格白天"), ("half_night", "半格夜間"),
    ]
    for key, name in labels:
        b = result["groups"][key]
        lines.append(
            f"{name:<12} {b['n']:>4} {_pct(b['int_ok'], b['n']):>8} {b['int_wrong']:>4} {b['int_reject']:>4} "
            f"{_pct(b['dec_ok'], b['dec_n']):>8} {b['dec_wrong']:>6} {b['dec_reject']:>6} {b['rotated']:>6} {b['align_wrong']:>6}"
        )
    if result["mistakes"]:
        lines += ["", "誤判（有讀到但整數不對）："]
        for t in result["mistakes"][:40]:
            lines.append(f"  {t.sample.time} {t.sample.path.name} 讀到 {t.pred_int} 應為 {t.sample.gt_int} "
                         f"狀態 {t.status} 畫面 {t.text} {t.kind}/{t.period}")
    if result["rejects"]:
        lines += ["", f"拒讀 {len(result['rejects'])} 張（列出前 40）："]
        for t in result["rejects"][:40]:
            lines.append(f"  {t.sample.time} {t.sample.path.name} 應為 {t.sample.gt_int} "
                         f"狀態 {t.status} 畫面 {t.text} {t.kind}/{t.period} {(t.note or '')[:60]}")
    return "\n".join(lines)


def cmd_eval(data_root: Path, json_out: Path | None = None) -> int:
    result = run_eval(data_root)
    print(format_report(result))
    if json_out is not None:
        payload = {
            "groups": result["groups"],
            "mistakes": [
                {"time": t.sample.time.isoformat(), "file": t.sample.path.name,
                 "pred": t.pred_int, "gt": t.sample.gt_int, "status": t.status, "kind": t.kind}
                for t in result["mistakes"]
            ],
            "rejects": [
                {"time": t.sample.time.isoformat(), "file": t.sample.path.name,
                 "gt": t.sample.gt_int, "status": t.status, "text": t.text, "kind": t.kind}
                for t in result["rejects"]
            ],
        }
        json_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n明細：{json_out}")
    g = result["groups"]["all"]
    return 0 if g["int_wrong"] == 0 else 1
