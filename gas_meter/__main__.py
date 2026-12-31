"""瓦斯表度數辨識。

辨識（預設）：
  uv run python -m gas_meter                  # 從攝影機截圖並辨識，結果記錄到 data/readings.csv
  uv run python -m gas_meter --image a.jpg    # 用現有圖片測試，不連攝影機
  uv run python -m gas_meter --debug          # 另外輸出 data/debug_cells.png，檢查格子有沒有對準

建立數字樣本（看到新的數字、或程式說「不確定」時）：
  uv run python -m gas_meter label 1534 --image data/unknown/20261211_090000.jpg
  → 把那張圖的 4 位數字分別存成 1、5、3、4 的樣本
  第一次建立、且畫面上下顛倒時，加 --rotate180

手動補一筆讀數（例如帳單上的抄表度數，當作計費期間的起點）：
  uv run python -m gas_meter add 2026-10-25 1514 --note "10 月帳單抄表度數"

查看目前有哪些數字的樣本：
  uv run python -m gas_meter templates

預覽 / 立刻發一次 Discord 週報（[weekly]，Webhook 在 .env 的 DISCORD_WEBHOOK_URL）：
  uv run python -m gas_meter weekly            # 只印出內容
  uv run python -m gas_meter weekly --send     # 發到 Discord

手動查一次欣泰石油氣帳單歷史（帳號 .env 的 HTGAS_USER_NO / HTGAS_USER_NAME）：
  uv run python -m gas_meter htgas             # 查完印出帳單清單，並寫入 data/gas.db

把最新確認的整數度數送到抄表網頁（LINE 登入，帳密在 .env）：
  uv run python -m gas_meter gasline-report --dry-run   # 登入、填表、截圖，不送出
  uv run python -m gas_meter gasline-report            # 真的送出

存對齊參考（攝影機小幅移動時，讀數前會把格子跟著移；templates/ 部署時不會被覆蓋）：
  uv run python -m gas_meter set-align-ref                  # 現在截一張
  uv run python -m gas_meter set-align-ref --image a.jpg    # 用舊的成功截圖（必須是當時格子還對得上的那張）
  uv run python -m gas_meter test-align                     # 對 data/latest.jpg 試對齊，不寫資料庫
  uv run python -m gas_meter test-align --image a.jpg       # 印出 dx/dy/縮放/分數，並存檢查圖

啟動所有背景服務（每小時排程 + 儀表板 + Discord + 欣泰）：NAS 的 Docker 跑這個
  uv run python -m gas_meter run
"""

import argparse
import sys
from pathlib import Path

from .capture import grab_frame, with_stream
from .config import Config, load_config
from .digits import (Templates, debug_sheet, load_gray, meter_gray, oriented,
                     sample_tag, save_digit_templates)
from .reading import format_success_line, take_reading


def cmd_read(cfg: Config, image_arg: Path | None, debug: bool, save: bool) -> int:
    out = take_reading(cfg, image_arg, save=save and image_arg is None)

    if out.status == "capture_failed":
        print(out.problem, file=sys.stderr)
        return 2

    reading = out.reading
    assert reading is not None and out.image is not None
    if debug:
        gray = oriented(load_gray(out.image), reading)
        print(f"格子位置檢查圖：{debug_sheet(gray, cfg.layout, cfg.data_dir / 'debug_cells.png')}")
    print(f"比對結果：{reading.detail()}" + ("（畫面上下顛倒，已自動轉正）" if reading.rotated else ""))
    if out.decimal_reading is not None:
        print(f"小數比對：{out.decimal_reading.detail()}")

    if out.status == "misaligned":
        print(f"⚠️  {out.problem}")
        if out.image:
            print(f"   截圖：{out.image}")
        return 1
    if out.status == "unknown_digit":
        missing = sorted(set(range(10)) - set(Templates(cfg.templates_dir).known_digits))
        print(f"❓ {out.problem}")
        print(f"   還沒有樣本的數字：{missing or '無'}")
        print(f"   請看這張圖的度數，再執行：uv run python -m gas_meter label <度數> --image {out.image}")
        return 1
    if out.status == "rejected":
        print(f"⚠️  讀到 {out.display}，但{out.problem}，判定為誤讀")
        return 1
    if out.status == "pending":
        print(f"⚠️  讀到 {out.display}，但{out.problem}，標成待確認")
        return 1

    print(format_success_line(out))
    return 0


def cmd_label(cfg: Config, value: str, image: Path, rotate180: bool | None) -> int:
    n = len(cfg.layout.centers_x)
    if not (value.isdigit() and len(value) == n):
        raise SystemExit(f"度數要是 {n} 位數字，例如 1533")
    templates = Templates(cfg.templates_dir)
    gray = load_gray(image)

    if rotate180 is None:
        gray = meter_gray(image, templates, cfg.layout)
    else:
        if rotate180:
            import cv2
            gray = cv2.rotate(gray, cv2.ROTATE_180)
            print("（以轉 180° 後的畫面建立樣本）")
    saved = save_digit_templates(templates, gray, cfg.layout, value, lambda i: sample_tag(image, i))
    for i, (ch, out) in enumerate(zip(value, saved)):
        print(f"第 {i + 1} 位 = {ch} → {out.relative_to(cfg.templates_dir.parent)}")
    print(f"目前樣本數：{templates.count()}")
    return 0


def cmd_set_align_ref(cfg: Config, image: Path | None, label: str = "") -> int:
    """用目前的格子座標，把度數窗（含外擴）存成對齊參考。label 是 day 或 night。"""
    from .align import load_align, save_reference

    if image is None:
        streams = [s for s in (cfg.stream, cfg.fallback_stream) if s]
        image = grab_frame([with_stream(cfg.rtsp_url, s) for s in streams], cfg.data_dir / "latest.jpg",
                           cfg.timeout_sec, cfg.retries, cfg.frames, cfg.warmup_frames)
    gray = load_gray(image)
    png, (x0, y0, x1, y1) = save_reference(
        gray, cfg.templates_dir, cfg.layout, cfg.decimal, load_align(), label)
    name = {"day": "白天", "night": "夜視"}.get(label, "預設")
    print(f"已存{name}對齊參考：{png.resolve()}")
    print(f"範圍（1280×720）：x {x0}–{x1}，y {y0}–{y1}")
    print("請打開這張圖，確認整數和小數的數字都在裡面。外框、m³ 和 1000/100/10/1 的字最好也在圖裡。")
    return 0


def cmd_test_align(cfg: Config, image: Path | None) -> int:
    """對一張圖做對齊並列出結果。不寫入讀數資料庫。"""
    import cv2
    from .align import draw_debug

    if image is None:
        image = cfg.data_dir / "latest.jpg"
        if not image.exists():
            streams = [s for s in (cfg.stream, cfg.fallback_stream) if s]
            image = grab_frame([with_stream(cfg.rtsp_url, s) for s in streams], image,
                               cfg.timeout_sec, cfg.retries, cfg.frames, cfg.warmup_frames)
    out = take_reading(cfg, image, save=False)
    aligned = out.align
    if aligned is None or aligned.score is None:
        why = "沒有參考圖" if aligned is None or aligned.reason == "no_ref" else "對齊已關閉"
        print(f"沒有對齊（{why}）")
    else:
        kind = {"homography": "單應", "template": "模板"}.get(aligned.method, aligned.method)
        used = "採用" if aligned.applied else f"不採用（{aligned.reason}）"
        extra = f" 內點 {aligned.inliers}" if aligned.inliers is not None else ""
        dx = 0 if aligned.dx is None else aligned.dx
        dy = 0 if aligned.dy is None else aligned.dy
        print(f"對齊：{kind} {used}  dx={dx:+d} dy={dy:+d} "
              f"縮放 {aligned.scale or 0:.3f} 分數 {aligned.score:.2f}{extra}")
    if out.status == "capture_failed":
        print(out.problem, file=sys.stderr)
        return 2
    if out.reading is not None:
        print(f"比對結果：{out.reading.detail()}" + ("（畫面上下顛倒，已自動轉正）" if out.reading.rotated else ""))
    print(f"度數：{out.display or '—'}  狀態：{out.status}" + (f"（{out.problem}）" if out.problem else ""))
    gray = load_gray(image)
    if gray.shape[1] != 1280 or gray.shape[0] != 720:
        gray = cv2.resize(gray, (1280, 720), interpolation=cv2.INTER_AREA)
    debug = cfg.data_dir / "align_debug.jpg"
    rectified = cfg.data_dir / "align_rectified.jpg"
    if aligned is not None:
        draw_debug(gray, aligned, cfg.layout, cfg.decimal, debug, rectified)
        print(f"檢查圖：{debug.resolve()}")
        if rectified.exists():
            print(f"拉正後的度數窗：{rectified.resolve()}")
    return 0 if aligned is not None and aligned.applied else 1


def cmd_templates(cfg: Config) -> int:
    t = Templates(cfg.templates_dir)
    counts = t.count()
    for d in range(10):
        print(f"  {d}: {counts.get(d, 0)} 張")
    missing = [d for d in range(10) if d not in counts]
    print(f"還沒有樣本的數字：{missing or '無(0~9 都有了)'}")
    return 0


def cmd_add(cfg: Config, day: str, value: str, at: str, note: str) -> int:
    from datetime import datetime
    from .storage import Record, append_record
    try:
        t = datetime.fromisoformat(f"{day}T{at}")
        number = float(value)
    except ValueError:
        print("日期要像 2026-10-25、時間像 12:00、度數像 1514 或 1514.25", file=sys.stderr)
        return 2
    decimals = value.split(".", 1)[1] if "." in value else ""
    rec = Record(t.isoformat(timespec="seconds"), int(number), "ok", note or "手動輸入",
                 source="manual", value=number, decimals=decimals)
    from .sanity import guard, load_sanity
    from .storage import prior_ok_before
    reason = guard(rec, prior_ok_before(cfg.data_dir, rec.time), load_sanity())
    rec_id = append_record(cfg.data_dir, rec)
    if reason:
        from .sanity import alert_suspect
        alert_suspect(cfg.data_dir, t, rec.display, reason)
        print(f"⚠️ 已加入第 {rec_id} 筆，但標成可疑：{reason}")
        return 1
    print(f"已加入第 {rec_id} 筆：{rec.time} {value} m³（手動輸入）")
    return 0


def cmd_fix_unknown_decimals(cfg: Config, apply: bool) -> int:
    from .storage import clear_fabricated_unknown_decimals, get_record
    found = clear_fabricated_unknown_decimals(cfg.data_dir, apply=apply)
    if not found:
        print("沒有發現小數不明卻被存成整數.0 的讀數。")
        return 0
    for rec in found:
        after = get_record(cfg.data_dir, rec.id) if apply and rec.id is not None else rec
        shown = after.display if after else rec.display
        print(f"{rec.time}  id={rec.id}  {rec.value} → {shown}  {rec.note}")
    if not apply:
        print(f"共 {len(found)} 筆。加 --apply 會把 value 清成空白，不改已經手動修正的。")
        return 0
    print(f"已清掉 {len(found)} 筆的假 .0。")
    return 0


def cmd_scan(cfg: Config, apply: bool) -> int:
    from .sanity import find_anomalies, load_sanity
    from .storage import all_records, set_status
    found = find_anomalies(all_records(cfg.data_dir), load_sanity())
    if not found:
        print("沒有發現倒退或增加過快的成功讀數。")
        return 0
    for rec, reason in found:
        print(f"{rec.time}  {rec.display or rec.number} m³  {reason}  id={rec.id}")
    if not apply:
        print(f"共 {len(found)} 筆。加 --apply 會標成可疑，不會刪掉。")
        return 0
    for rec, reason in found:
        if rec.id is not None:
            set_status(cfg.data_dir, rec.id, "suspect", reason)
    print(f"已把 {len(found)} 筆標成可疑。")
    return 0


def cmd_htgas(cfg: Config) -> int:
    from . import htgas
    settings = htgas.load_settings()
    if not settings.configured:
        print("沒設定欣泰帳號。請在 .env 填 HTGAS_USER_NO 和 HTGAS_USER_NAME 後再試。")
        return 2
    print(f"查欣泰：用戶 {settings.user_no_masked} / {settings.user_name_masked}（最多試 {settings.max_retries} 次驗證碼）")
    result = htgas.run_sync(cfg)
    if not result.ok:
        print(f"❌ 失敗：{result.error}（驗證碼試了 {result.captcha_tries} 次）")
        return 1
    print(f"✅ 共 {len(result.bills)} 期，驗證碼第 {result.captcha_tries} 次過關")
    print(f"{'年月':>7s}  {'指針':>6s}  {'計費':>5s}  {'金額':>6s}  狀態")
    for b in result.bills:
        y, m = b.ym[:4], int(b.ym[4:])
        print(f"{y}/{m:<3d}   {b.pointer:>6.0f}  {b.usage:>5.0f}  {b.amount:>6.0f}  {b.status}")
    return 0


def cmd_gasline_report(cfg: Config, dry_run: bool, reading: str | None) -> int:
    from . import gasline
    settings = gasline.load_settings()
    if not settings.url:
        print("還沒設定回報網址。請在 NAS 的 config.toml [gasline] 填 url。")
        return 2
    if not settings.email or not settings.password:
        print("還沒設定 LINE 帳密。請在 .env 填 GASLINE_LINE_EMAIL 和 GASLINE_LINE_PASSWORD。")
        return 2
    reading_int = None
    if reading is not None:
        try:
            reading_int = int(reading)
        except ValueError:
            print("度數要是整數，例如 1533", file=sys.stderr)
            return 2
    print(("試跑" if dry_run else "送出") + f"：帳號 {settings.email_masked}"
          + (f"、度數 {reading_int} m³" if reading_int is not None else "、用最新確認的整數度數")
          + "。截圖和 HTML 會存在 data/gasline/。")
    result = gasline.submit_and_notify(cfg, reading_int, dry_run=dry_run, force=True, auto=False)
    if result.dump_dir:
        print(f"這次的畫面：{result.dump_dir}")
    if result.photo_path:
        attached = "已附上" if result.photo_data_url_len else "沒附上"
        print(f"照片：{attached}（{result.photo_path}"
              + (f"，data URL {result.photo_data_url_len} 字" if result.photo_data_url_len else "")
              + "）")
    if result.ok:
        print(f"✅ {result.message}" + (f"（{result.confirmation}）" if result.confirmation and result.confirmation != result.message else ""))
        return 0
    print(f"❌ {result.message}")
    return 1


def cmd_weekly(cfg: Config, send: bool, day: str | None) -> int:
    from datetime import date
    from .weekly import WeeklyReporter

    today = date.fromisoformat(day) if day else date.today()
    reporter = WeeklyReporter(cfg)
    if not send:
        content, image = reporter.build(None, today)
        print(content)
        print(f"\n（附圖：{image if image and image.exists() else '無'}；加 --send 才會發到 Discord）")
        return 0
    err = reporter.send(None, today, f"manual-{today.isoformat()}")
    print(f"發送失敗：{err}" if err else "已發到 Discord")
    return 1 if err else 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="gas_meter", description="辨識瓦斯表整數度數")
    ap.add_argument("--image", type=Path, help="用現有圖片測試，不連攝影機")
    ap.add_argument("--debug", action="store_true", help="輸出格子位置檢查圖")
    ap.add_argument("--no-save", action="store_true", help="不寫入讀數紀錄")
    sub = ap.add_subparsers(dest="cmd")

    lp = sub.add_parser("label", help="用一張圖和正確度數建立數字樣本")
    lp.add_argument("value", help="這張圖的整數度數，例如 1533")
    lp.add_argument("--image", type=Path, dest="label_image", help="預設為 data/latest.jpg")
    orient = lp.add_mutually_exclusive_group()
    orient.add_argument("--rotate180", action="store_true", default=None, help="畫面是上下顛倒的")
    orient.add_argument("--upright", action="store_false", dest="rotate180", help="畫面是正的")
    lp.set_defaults(rotate180=None)

    sub.add_parser("templates", help="列出目前有哪些數字的樣本")

    adp = sub.add_parser("add", help="手動補一筆讀數（例如帳單上的抄表度數）")
    adp.add_argument("day", help="日期，例如 2026-10-25")
    adp.add_argument("value", help="度數，例如 1514 或 1514.25")
    adp.add_argument("--at", default="12:00", help="時間，預設 12:00")
    adp.add_argument("--note", default="", help="備註，例如「10 月帳單抄表度數」")

    wp = sub.add_parser("weekly", help="預覽或立刻發一次 Discord 週報")
    wp.add_argument("--send", action="store_true", help="發到 Discord（預設只印出內容）")
    wp.add_argument("--day", help="當作哪一天的週報，例如 2026-12-14（預設今天）")

    sub.add_parser("htgas", help="手動查一次欣泰石油氣帳單歷史（寫入 data/gas.db）")

    gp = sub.add_parser("gasline-report", help="把確認過的整數度數送到抄表網頁（LINE 登入）")
    gp.add_argument("--dry-run", action="store_true",
                    help="登入、找到表單、填入度數並截圖，不按送出")
    gp.add_argument("--reading", help="指定整數度數；沒填就用最新一筆確認過的成功讀數")

    sub.add_parser("run", help="啟動排程 + 儀表板 + Discord + 欣泰 + 瓦斯回報（NAS 跑這個）")
    ar = sub.add_parser("set-align-ref", help="用目前的格子座標存對齊參考圖（templates/align_ref.png）")
    ar.add_argument("--image", type=Path, dest="align_image", help="用這張圖，不連攝影機")
    ar.add_argument("--when", choices=("day", "night"), default="",
                    help="存成白天或夜視參考。兩張都有時，每次對齊選分數較高的那張")
    ta = sub.add_parser("test-align", help="試對齊並存檢查圖，不寫入讀數資料庫")
    ta.add_argument("--image", type=Path, dest="test_align_image", help="預設 data/latest.jpg")
    sc = sub.add_parser("scan-anomalies", help="找出成功讀數裡倒退或增加過快的，預設只列出")
    sc.add_argument("--apply", action="store_true", help="把找到的讀數標成可疑")
    fx = sub.add_parser("fix-unknown-decimals", help="小數讀成 ?? 卻被存成整數.0 的，預設只列出")
    fx.add_argument("--apply", action="store_true", help="把這些讀數的 value 清成空白（不改手動修正過的）")
    ev = sub.add_parser("eval", help="用資料集離線評估辨識正確率（不寫入正式資料庫）")
    ev.add_argument("--data", type=Path, required=True, help="資料集目錄，含 config/、templates/、data/")
    ev.add_argument("--json", type=Path, dest="eval_json", help="把明細寫成 JSON")
    tf = sub.add_parser("templates-fix", help="用已確認讀數在對齊後重切整數樣本，並刪掉對不準的舊樣本")
    tf.add_argument("--apply", action="store_true", help="真的寫入 templates/；預設只預覽")

    args = ap.parse_args()

    if args.cmd == "run":
        from .app import run_app
        return run_app(load_config())
    if args.cmd == "label":
        cfg = load_config(need_camera=False)
        return cmd_label(cfg, args.value, args.label_image or cfg.data_dir / "latest.jpg", args.rotate180)
    if args.cmd == "add":
        return cmd_add(load_config(need_camera=False), args.day, args.value, args.at, args.note)
    if args.cmd == "templates":
        return cmd_templates(load_config(need_camera=False))
    if args.cmd == "weekly":
        return cmd_weekly(load_config(need_camera=False), args.send, args.day)
    if args.cmd == "htgas":
        return cmd_htgas(load_config(need_camera=False))
    if args.cmd == "gasline-report":
        return cmd_gasline_report(load_config(need_camera=False), args.dry_run, args.reading)
    if args.cmd == "scan-anomalies":
        return cmd_scan(load_config(need_camera=False), args.apply)
    if args.cmd == "fix-unknown-decimals":
        return cmd_fix_unknown_decimals(load_config(need_camera=False), args.apply)
    if args.cmd == "eval":
        from .eval import cmd_eval
        return cmd_eval(args.data, args.eval_json)
    if args.cmd == "templates-fix":
        from .templates_fix import cmd_templates_fix
        return cmd_templates_fix(load_config(need_camera=False), args.apply)
    if args.cmd == "set-align-ref":
        cfg = load_config(need_camera=args.align_image is None)
        return cmd_set_align_ref(cfg, args.align_image, args.when or "")
    if args.cmd == "test-align":
        need = args.test_align_image is None and not (load_config(need_camera=False).data_dir / "latest.jpg").exists()
        cfg = load_config(need_camera=need)
        return cmd_test_align(cfg, args.test_align_image)
    cfg = load_config(need_camera=args.image is None)
    return cmd_read(cfg, args.image, args.debug, not args.no_save)


if __name__ == "__main__":
    sys.exit(main())
