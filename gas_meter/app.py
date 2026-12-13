"""每日排程 + 網頁儀表板 + Discord 週報 + 欣泰自報度數的啟動入口。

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
    """排程完順便查欣泰帳單；背景執行緒，不擋主流程、錯誤只記 log。"""
    def job():
        try:
            from . import htgas
            htgas.run_sync(cfg)
        except Exception:  # noqa: BLE001
            log.exception("欣泰帳單查詢執行緒錯誤")
    threading.Thread(target=job, daemon=True, name="htgas-sync").start()


def _run_htgas_submit_if_due(cfg: Config, out) -> None:
    """雙月 20 日：讀表成功後自動把度數送到欣泰自報度數網站，結果發到 Discord。"""
    def job():
        from datetime import datetime
        from . import htgas
        from .weekly import WeeklyReporter, send_discord
        try:
            s = htgas.load_submit_day_settings()
            today = datetime.now().date()
            if not s.enabled or not htgas.is_submit_day(today, s):
                return
            period = today.strftime("%Y-%m")
            webhook = WeeklyReporter(cfg).ws.webhook  # 沒設就不發 Discord（但還是會送欣泰）
            if out is None or not out.ok or out.number is None:
                msg = (f"⚠️ **今天（{today:%m/%d}）是自報度數日，但讀表沒成功**：{out.status if out else '沒有讀取'}。"
                       f"請自己去 <{htgas.SUBMIT_URL}> 填寫度數。")
                log.warning("自報度數日（%s）讀表沒成功，不送出", today)
                if webhook:
                    send_discord(webhook, msg)
                return
            reading_int = int(out.number)
            log.info("自報度數日（%s）：讀到 %s m³，準備送到欣泰", today, reading_int)
            result = htgas.run_submit(cfg, reading_int, dry_run=False, period_key=period)
            head = f"📤 **自動自報度數** {today:%m/%d}"
            if result.error == "already_submitted":
                return  # 已經送過，不洗版
            if result.ok:
                content = f"{head}\n✅ 已送出 **{result.reading} m³** 到欣泰（地址 {result.address_shown}；驗證碼第 {result.captcha_tries} 次過關）"
            else:
                content = (f"{head}\n❌ **送出失敗**：{result.message}\n"
                           f"請自己去 <{htgas.SUBMIT_URL}> 填寫度數 {reading_int} m³。")
            if webhook:
                send_discord(webhook, content)
        except Exception:  # noqa: BLE001
            log.exception("自報度數執行緒錯誤")
    threading.Thread(target=job, daemon=True, name="htgas-submit").start()


def start_background_services(cfg: Config) -> None:
    """每日排程 + 網頁儀表板 + Discord 週報 + 欣泰自動查帳單 / 自動報度數。"""
    from werkzeug.serving import make_server

    from .dashboard import Services, create_dashboard
    from .scheduler import DailyScheduler, LearnScheduler
    from .weekly import WeeklyReporter

    weekly = WeeklyReporter(cfg)
    log.info(weekly.describe())

    def on_scheduled(out):
        # 排程讀完：Discord 週報（週一）→ 欣泰查帳單歷史 → 雙月 20 日自動送度數
        weekly.on_scheduled_reading(out)
        _run_htgas_sync(cfg)
        _run_htgas_submit_if_due(cfg, out)

    scheduler = DailyScheduler(cfg, on_scheduled, on_catch_up=weekly.on_scheduled_reading)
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
