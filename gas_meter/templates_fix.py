"""在對齊後的畫面上，用已確認讀數重切整數樣本，並拿掉對不準的舊樣本。

部署不會覆蓋 NAS 的 templates/。升級後在容器內執行：
  python -m gas_meter templates-fix
預設只列出會做的事；加 --apply 才寫入。
"""

from __future__ import annotations

import logging
from pathlib import Path

import cv2
import numpy as np

from .align import align_frame, apply_align, window_sanity
from .config import Config
from .digits import Templates, cut_cells, load_gray, _score_glyph
from .storage import all_records

log = logging.getLogger("gas_bot")

MAX_PER_DIGIT = 16
KEEP_PREFIX = ("auto_", "fix_", "edit_")


def _image_for(cfg: Config, rec) -> Path | None:
    if rec.image:
        p = Path(rec.image)
        if p.is_file():
            return p
        cand = cfg.data_dir / p.parent.name / p.name
        if cand.is_file():
            return cand
        for folder in ("unknown", "pending", "learned", "suspect", "misaligned"):
            cand = cfg.data_dir / folder / p.name
            if cand.is_file():
                return cand
    return None


def _aligned_cells(cfg: Config, image: Path) -> list[np.ndarray] | None:
    gray = load_gray(image)
    if gray.shape[1] != 1280 or gray.shape[0] != 720:
        gray = cv2.resize(gray, (1280, 720), interpolation=cv2.INTER_AREA)
    aligned = align_frame(gray, cfg.templates_dir, layout=cfg.layout, decimal=cfg.decimal)
    work, layout, _dec, scale = apply_align(gray, aligned, cfg.layout, cfg.decimal)
    ok, _ = window_sanity(work, layout, cfg.decimal)
    if not ok:
        return None
    return cut_cells(work, layout, scale)


def plan_fix(cfg: Config) -> dict:
    records = [r for r in all_records(cfg.data_dir)
               if r.reading is not None and (r.status == "ok" or r.edited_at) and not r.decimals_unknown()]
    harvest: list[tuple[int, int, np.ndarray, str]] = []
    skipped = 0
    n = len(cfg.layout.centers_x)
    seen_img: set[str] = set()
    extras: list[tuple] = []
    for folder in ("unknown", "pending", "learned"):
        d = cfg.data_dir / folder
        if not d.is_dir():
            continue
        for path in sorted(d.glob("*.jpg")):
            extras.append(path)
    latest = cfg.data_dir / "latest.jpg"
    if latest.is_file():
        extras.append(latest)

    by_name = {}
    for rec in all_records(cfg.data_dir):
        if rec.image:
            by_name[Path(rec.image).name] = rec

    for rec in records:
        image = _image_for(cfg, rec)
        if image is None:
            continue
        seen_img.add(image.name)
        cells = _aligned_cells(cfg, image)
        if cells is None:
            skipped += 1
            continue
        digits = str(int(rec.reading)).zfill(n)
        if len(digits) != n:
            continue
        stamp = rec.time.replace("-", "").replace(":", "").replace("T", "_")[:15]
        for i, cell in enumerate(cells):
            if float(cell.std()) < 12:
                continue
            harvest.append((int(digits[i]), i, cell, f"fix_{stamp}_p{i + 1}"))

    ok_timeline = [(r.time, int(r.reading)) for r in all_records(cfg.data_dir)
                   if r.status == "ok" and r.reading is not None]
    for path in extras:
        if path.name in seen_img:
            continue
        rec = by_name.get(path.name)
        reading = None
        stamp = path.stem
        if rec is not None and rec.reading is not None and (rec.status == "ok" or rec.edited_at):
            reading = int(rec.reading)
            stamp = rec.time.replace("-", "").replace(":", "").replace("T", "_")[:15]
        elif ok_timeline:
            # 失敗圖：用前後成功讀數夾出來的整數（單調遞增）
            t = rec.time if rec is not None else ""
            before = [x for x in ok_timeline if not t or x[0] <= t]
            after = [x for x in ok_timeline if t and x[0] >= t]
            if before and after and before[-1][1] == after[0][1]:
                reading = before[-1][1]
            elif before and not after:
                reading = before[-1][1]
        if reading is None:
            continue
        cells = _aligned_cells(cfg, path)
        if cells is None:
            skipped += 1
            continue
        digits = str(reading).zfill(n)
        for i, cell in enumerate(cells):
            if float(cell.std()) < 12:
                continue
            harvest.append((int(digits[i]), i, cell, f"fix_{stamp}_p{i + 1}"))
        seen_img.add(path.name)
    # 每個數字最多留幾張，白天夜間都盡量留
    by_digit: dict[int, list] = {}
    for item in harvest:
        by_digit.setdefault(item[0], []).append(item)
    keep_new = []
    for digit, items in by_digit.items():
        keep_new.extend(items[-MAX_PER_DIGIT:])

    drop: list[Path] = []
    # 用新切的格子檢查舊樣本：跟自己的數字不像、卻比較像別的數字 → 刪
    probes: dict[int, list[np.ndarray]] = {}
    for digit, _i, cell, _tag in keep_new:
        probes.setdefault(digit, []).append(cell)
    for digit in range(10):
        folder = cfg.templates_dir / str(digit)
        if not folder.is_dir() or digit not in probes:
            continue
        for path in sorted(folder.glob("*.png")):
            img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
            if img is None:
                drop.append(path)
                continue
            own = max(_score_glyph(cell, img, False) for cell in probes[digit])
            other = -1.0
            for other_d, cells in probes.items():
                if other_d == digit:
                    continue
                other = max(other, max(_score_glyph(cell, img, False) for cell in cells))
            # 只刪明顯切歪或標錯的：跟自己的數字很不像
            if own < 0.70:
                drop.append(path)
    return {"harvest": keep_new, "drop": drop, "skipped": skipped}


def apply_fix(cfg: Config, plan: dict | None = None) -> dict:
    plan = plan or plan_fix(cfg)
    templates = Templates(cfg.templates_dir)
    written = []
    existing = {p.name for d in range(10) for p in (cfg.templates_dir / str(d)).glob("*.png")}
    for digit, _i, cell, tag in plan["harvest"]:
        name = f"{tag}.png"
        if name in existing:
            continue
        written.append(templates.add(digit, cell, tag))
        existing.add(name)
    removed = []
    for path in plan["drop"]:
        if path.is_file():
            path.unlink()
            removed.append(path)
    return {"written": written, "removed": removed, "skipped": plan["skipped"]}


def cmd_templates_fix(cfg: Config, apply: bool) -> int:
    plan = plan_fix(cfg)
    print(f"可重切的確認讀數格子：{len(plan['harvest'])}（對齊窗不健全略過 {plan['skipped']} 張）")
    counts: dict[int, int] = {}
    for digit, _i, _c, _t in plan["harvest"]:
        counts[digit] = counts.get(digit, 0) + 1
    for d in range(10):
        print(f"  將補 {d}: {counts.get(d, 0)} 張")
    print(f"對不準、建議刪除的舊樣本：{len(plan['drop'])}")
    for p in plan["drop"][:30]:
        print(f"  刪 {p.parent.name}/{p.name}")
    if not apply:
        print("這是預覽。加上 --apply 才會寫入 templates/。")
        return 0
    result = apply_fix(cfg, plan)
    print(f"已寫入 {len(result['written'])} 張，刪除 {len(result['removed'])} 張。")
    print("目前樣本數：", Templates(cfg.templates_dir).count())
    return 0
