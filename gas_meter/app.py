"""排程 + 網頁儀表板 + Discord 週報 + 欣泰自報度數的啟動入口。

啟動：uv run python -m gas_meter run

和舊版的差別：這一版拿掉了 LINE Bot（連同 Cloudflare 臨時通道）。
所有通知改走 Discord Webhook（[weekly]，.env 的 DISCORD_WEBHOOK_URL），
瓦斯公司回報改走欣泰官網的「自報度數」頁（雙月 20 日自動送）。
"""

import logging
import socket
import threading
import time
from logging.handlers import RotatingFileHandler

from .config import Config, load_config, load_section

log = logging.getLogger("gas_bot")  # 日誌名稱保留 "gas_bot"，舊的 data/gas.log 讀寫規則不變


def setup_logging(cfg: Config) -> None:
    """同時印在畫面上（docker logs 看得到）和寫進 data/gas.log（儀表板「執行紀錄」看得到）。"""
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%m/%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    file = RotatingFileHandler(cfg.data_dir / "gas.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    file.setFormatter(fmt)
    root.handlers[:] = [console, file]
    logging.getLogger("werkzeug").setLevel(logging.WARNING)  # 不記每一次網頁請求，紀錄比較乾淨


def _ensure_port_free(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            raise SystemExit(f"port {port} 已經有程式在用，瓦斯小幫手可能已經在執行了。\n"
                             f"查看是誰：lsof -iTCP:{port} -sTCP:LISTEN")


def _run_htgas_sync(cfg: Config) -> None:
    """查一次欣泰帳單；背景執行緒，不擋主流程、錯誤只記 log。呼叫端要自己擋成一天一次。"""
    def job():
        try:
            from . import htgas
            htgas.run_sync(cfg)
        except Exception:  # noqa: BLE001
            log.exception("欣泰帳單查詢執行緒錯誤")
    threading.Thread(target=job, daemon=True, name="htgas-sync").start()


def _notify_once(cfg: Config, webhook: str, key: str, content: str) -> None:
    """同一天同一種提醒只發一則。先記下再送，失敗也不要下一個小時再發一次。"""
    from .storage import add_notice, notice_sent
    from .weekly import send_discord
    if notice_sent(cfg.data_dir, key):
        return
    if not webhook:
        log.warning("%s（沒有 Discord，不發）", content.replace("\n", " "))
        add_notice(cfg.data_dir, key, "sent", "沒有 Discord")
        return
    add_notice(cfg.data_dir, key, "sent", "")
    err = send_discord(webhook, content)
    if err:
        log.error("Discord 提醒發送失敗：%s", err)


def _run_htgas_submit(cfg: Config, reading_int: int, today) -> None:
    """把指定的整數度數送到欣泰。本期已經送過就不再送；送出失敗的 Discord 一天只提醒一次，下一個小時還會再試。"""
    def job():
        from . import htgas
        from .weekly import WeeklyReporter
        try:
            period = today.strftime("%Y-%m")
            webhook = WeeklyReporter(cfg).ws.webhook
            log.info("自報度數日（%s）：讀到 %s m³，準備送到欣泰", today, reading_int)
            result = htgas.run_submit(cfg, reading_int, dry_run=False, period_key=period)
            head = f"📤 **自動自報度數** {today:%m/%d}"
            if result.error == "already_submitted":
                return
            if result.error == "not_open":
                from .storage import add_notice
                add_notice(cfg.data_dir, f"submit-not-open-{today.isoformat()}", "sent", result.message)
                log.info("自報度數尚未開放，今天略過、不發失敗提醒（驗證碼第 %d 次）", result.captcha_tries)
                return
            if result.ok:
                content = (f"{head}\n✅ 已送出 **{result.reading} m³** 到欣泰"
                           f"（地址 {result.address_shown}；驗證碼第 {result.captcha_tries} 次過關）")
                if webhook:
                    from .weekly import send_discord
                    send_discord(webhook, content)
                return
            content = (f"{head}\n❌ **送出失敗**：{result.message}\n"
                       f"請自己去 <{htgas.SUBMIT_URL}> 填寫度數 {reading_int} m³。"
                       f"若是暫時失敗，下一個小時讀到度數還會再試一次，這則提醒今天不會重複。")
            _notify_once(cfg, webhook, f"submit-api-fail-{today.isoformat()}", content)
        except Exception:  # noqa: BLE001
            log.exception("自報度數執行緒錯誤")
    threading.Thread(target=job, daemon=True, name="htgas-submit").start()


def _reading_int_for_submit(cfg: Config, run) -> int | None:
    """這個時段可以拿去自報的整數度數。略過（該時段已經有成功讀數）不算失敗，用那筆既有的度數。"""
    out = run.outcome
    if out is not None and out.ok and out.number is not None:
        return int(out.number)
    if not run.skipped:
        return None
    from .storage import latest_slot_reading
    from .scheduler import SOURCE
    rec = latest_slot_reading(cfg.data_dir, run.slot_start, run.slot_end, SOURCE)
    if rec is not None and rec.status == "ok" and rec.number is not None:
        return int(rec.number)
    return None


def handle_scheduled_run(cfg: Config, weekly, run) -> None:
    """一個時段讀完之後：週報每週一次、帳單每天一次、自報度數每期一次。

    run.skipped（這個時段已經有紀錄）不是讀數失敗，不會發「讀表沒成功」的警告。
    連續失敗的 Discord 提醒一天最多一則。
    """
    from . import htgas
    from .scheduler import anchor_hm, plan_side_effects
    from .scheduler import _parse_times
    from .storage import add_notice, htgas_submit_done, htgas_sync_status, notice_sent
    from .config import load_section

    today = run.slot_start.date()
    sched = load_section("schedule")
    anchor = anchor_hm(_parse_times(sched.get("daily_times", ["12:00"])))
    alert_after = int(sched.get("failure_alert_after", 3))
    submit_s = htgas.load_submit_day_settings()
    last_try = (htgas_sync_status(cfg.data_dir).get("last_try_at") or "")[:10]
    bill_checked = last_try == today.isoformat() or notice_sent(cfg.data_dir, f"htgas-sync-{today.isoformat()}")
    period = htgas.submit_period_key(today, submit_s)
    reading_int = _reading_int_for_submit(cfg, run)
    pending = run.outcome is not None and run.outcome.status == "pending"
    plan = plan_side_effects(
        slot_start_at=run.slot_start, anchor=anchor,
        weekday_is_report_day=bool(weekly.ws.enabled and today.isoweekday() == weekly.ws.weekday),
        weekly_already_sent=notice_sent(cfg.data_dir, f"weekly-{today.isoformat()}"),
        bill_checked_today=bill_checked,
        is_submit_day=bool(submit_s.enabled and htgas.in_submit_window(today, submit_s)),
        already_submitted=htgas_submit_done(cfg.data_dir, period),
        reading_int=reading_int, skipped=run.skipped, pending=pending,
        failure_streak=run.failure_streak, alert_after=alert_after,
        failure_alert_sent=notice_sent(cfg.data_dir, f"read-fail-{today.isoformat()}"),
        submit_warning_sent=notice_sent(cfg.data_dir, f"submit-warn-{today.isoformat()}"),
        submit_closed_today=notice_sent(cfg.data_dir, f"submit-not-open-{today.isoformat()}"),
    )
    if plan.weekly:
        weekly.on_scheduled_reading(run.outcome)
    if plan.bill_sync:
        add_notice(cfg.data_dir, f"htgas-sync-{today.isoformat()}", "sent", "已排程")
        _run_htgas_sync(cfg)
    if plan.submit_reading is not None:
        _run_htgas_submit(cfg, plan.submit_reading, today)
    webhook = weekly.ws.webhook
    if plan.submit_warning:
        from . import htgas as htgas_mod
        _notify_once(cfg, webhook, f"submit-warn-{today.isoformat()}",
                     (f"⚠️ **今天在自報度數的試送期間**（{today:%m/%d}），{anchor[0]:02d}:{anchor[1]:02d} 之後連續 "
                      f"{run.failure_streak} 次沒讀到度數。請自己去 <{htgas_mod.SUBMIT_URL}> 填寫。"
                      f"若後來的整點讀成功，還是會自動補送；這則提醒今天不會再發。"))
    if plan.failure_alert:
        status = run.outcome.status if run.outcome else "沒有讀取"
        _notify_once(cfg, webhook, f"read-fail-{today.isoformat()}",
                     (f"⚠️ 瓦斯表連續 {run.failure_streak} 次排程讀數失敗（最近一次：{status}）。"
                      f"請看儀表板的執行紀錄。今天不會再重複提醒。"))


def start_background_services(cfg: Config) -> None:
    """每小時排程 + 網頁儀表板 + Discord 週報 + 欣泰自動查帳單 / 自動報度數。"""
    from werkzeug.serving import make_server

    from .dashboard import Services, create_dashboard
    from .scheduler import DailyScheduler, LearnScheduler
    from .weekly import WeeklyReporter

    weekly = WeeklyReporter(cfg)
    log.info(weekly.describe())

    def on_done(run):
        # 週報每週一次、帳單每天一次、自報度數每期一次；略過的時段不會當成讀數失敗
        handle_scheduled_run(cfg, weekly, run)

    scheduler = DailyScheduler(cfg, on_done)
    scheduler.start()
    LearnScheduler(cfg).start()

    d = load_section("dashboard")
    if not d.get("enabled", True):
        return
    host, port = str(d.get("host", "0.0.0.0")), int(d.get("port", 8788))
    _ensure_port_free(port)
    services = Services(cfg=cfg, scheduler=scheduler, weekly=weekly)
    server = make_server(host, port, create_dashboard(cfg, services), threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True, name="dashboard").start()
    log.info("📊 儀表板：http://127.0.0.1:%d%s", port,
             "（其他裝置請用這台機器的區域網路 IP）" if host == "0.0.0.0" else "")


def run_app(cfg: Config) -> int:
    """進入點：啟動所有背景服務並 block。Ctrl+C 結束。"""
    setup_logging(cfg)
    start_background_services(cfg)
    log.info("瓦斯小幫手啟動完成（排程 + 儀表板 + Discord + 欣泰），按 Ctrl+C 結束")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0
