"""LINE Bot：在群組或私訊輸入「報瓦斯」，就截圖辨識並回覆度數（附截圖）。

啟動：uv run python -m gas_meter bot

LINE 只能把訊息送到公開的 HTTPS 網址，所以啟動時會：
1. 在本機 127.0.0.1:<port> 開一個小型網頁伺服器接收 LINE 的訊息
2. 用 cloudflared 開一條 Cloudflare 臨時通道（https://xxxx.trycloudflare.com，不用註冊）
3. 呼叫 LINE API，把 Webhook 網址自動更新成這條通道
臨時通道的網址每次啟動都會變，但第 3 步會自動更新，所以不用手動去 LINE 後台改。
"""

import logging
import os
import re
import secrets
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from flask import Flask, abort, request, send_from_directory
from linebot.v3 import WebhookParser
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (ApiClient, ApiException, Configuration, ImageMessage,
                                  MessagingApi, PushMessageRequest, ReplyMessageRequest,
                                  SetWebhookEndpointRequest, TestWebhookEndpointRequest,
                                  TextMessage)
from linebot.v3.webhooks import (FollowEvent, GroupSource, JoinEvent, LeaveEvent, MessageEvent,
                                 RoomSource, TextMessageContent, UnfollowEvent)

from .config import Config, load_section
from .reading import Outcome, take_reading
from .storage import forget_chat, known_chats, remember_chat, set_chat_name

log = logging.getLogger("gas_bot")

REUSE_SEC = 20        # 有人剛問過（20 秒內），直接用那次的結果，不重複截圖
KEEP_PUBLIC_IMAGES = 20
IMAGE_NAME = re.compile(r"^[A-Za-z0-9_-]+\.jpg$")


DEFAULT_MESSAGE = "瓦斯表度數：{reading} m³, 截圖時間 {time}"


@dataclass
class LineSettings:
    channel_secret: str
    access_token: str
    allowed_ids: set[str]
    keywords: set[str]
    help_keywords: set[str]
    send_image: bool
    port: int
    public_url: str
    message: str = DEFAULT_MESSAGE


def load_line_settings() -> LineSettings:
    secret = os.environ.get("LINE_CHANNEL_SECRET", "").strip()
    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
    if not secret or not token:
        raise SystemExit("找不到 LINE_CHANNEL_SECRET 或 LINE_CHANNEL_ACCESS_TOKEN，請在 .env 設定（見 .env.example）")
    allowed = {x.strip() for x in os.environ.get("LINE_ALLOWED_IDS", "").split(",") if x.strip()}
    s = load_section("line")
    return LineSettings(
        channel_secret=secret,
        access_token=token,
        allowed_ids=allowed,
        keywords={k.strip() for k in s.get("keywords", ["報瓦斯"])},
        help_keywords={k.strip() for k in s.get("help_keywords", ["瓦斯說明"])},
        send_image=bool(s.get("send_image", True)),
        port=int(s.get("port", 8765)),
        public_url=str(s.get("public_url", "")).rstrip("/"),
        message=str(load_section("report").get("message", DEFAULT_MESSAGE)).strip(),
    )


def format_reading(template: str, out: Outcome) -> str:
    """把 config.toml [report] message 範本填上度數和截圖時間。"""
    try:
        return template.format(reading=out.display, time=out.time.strftime("%m/%d %H:%M"))
    except (KeyError, IndexError, ValueError) as e:
        log.error("config.toml [report] message 格式有誤（%s），改用預設格式", e)
        return DEFAULT_MESSAGE.format(reading=out.display, time=out.time.strftime("%m/%d %H:%M"))


def normalize(text: str) -> str:
    """去掉 @提及 和空白，例如「@瓦斯小幫手 報瓦斯」→「報瓦斯」。"""
    text = re.sub(r"@\S+", " ", text)
    return re.sub(r"\s+", "", text)


def chat_id_of(source) -> str:
    if isinstance(source, GroupSource):
        return source.group_id
    if isinstance(source, RoomSource):
        return source.room_id
    return source.user_id


def _short_time(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%m/%d %H:%M")
    except ValueError:
        return iso


def format_outcome(out: Outcome, template: str = DEFAULT_MESSAGE) -> str:
    last = out.last
    last_line = f"最後一次確認的度數：{last.display} m³（{_short_time(last.time)}）" if last else "還沒有成功的紀錄"
    when = out.time.strftime("%m/%d %H:%M")

    if out.status == "ok":
        return format_reading(template, out)
    if out.status == "unknown_digit":
        return (f"⚠️ 這次有數字認不出來：{out.text}\n"
                f"（? 是還沒學過的數字，請看附圖確認）\n{last_line}\n截圖時間 {when}")
    if out.status == "pending":
        return (f"⚠️ 讀到 {out.display} m³，但{out.problem}。\n"
                f"先標成「待確認」，請看附圖；之後的讀數接得上就會自動確認。\n{last_line}\n截圖時間 {when}")
    if out.status == "rejected":
        return f"⚠️ 讀到 {out.display}，但{out.problem}，可能是誤讀，請看附圖確認。\n{last_line}"
    return f"📷 攝影機截圖失敗（可能是 Wi-Fi 不穩），請稍後再試。\n{last_line}"


HELP_TEXT = ("我是瓦斯表小幫手 🔥\n"
             "輸入「報瓦斯」，我會拍一張瓦斯表、回報目前的度數（約 15～40 秒）。\n"
             "另外每逢雙月 24 日中午，我會自己報一次度數。")


class GasBot:
    def __init__(self, cfg: Config, settings: LineSettings):
        self.cfg = cfg
        self.s = settings
        self.parser = WebhookParser(settings.channel_secret)
        self.api_config = Configuration(access_token=settings.access_token)
        self.public_url = settings.public_url
        self.public_dir = cfg.data_dir / "public"
        self._lock = threading.Lock()
        self._last: tuple[float, Outcome] | None = None
        self._known_chats: set[str] = set()
        self._named: set[str] = set()  # 這次啟動已經查過名稱的聊天

    # ---------- 收訊息 ----------
    def handle_webhook(self, body: str, signature: str) -> None:
        events = self.parser.parse(body, signature)  # 簽章不對會丟 InvalidSignatureError
        for ev in events:
            # 截圖要十幾秒，先讓 LINE 收到 200，再在背景處理
            threading.Thread(target=self._dispatch, args=(ev,), daemon=True).start()

    def _dispatch(self, ev) -> None:
        try:
            source = getattr(ev, "source", None)
            if source is None:
                return
            chat_id = chat_id_of(source)
            self._track_chat(ev, source, chat_id)

            if isinstance(ev, (JoinEvent, FollowEvent)):
                kind = "群組" if isinstance(source, GroupSource) else "聊天室" if isinstance(source, RoomSource) else "好友"
                name = self.chat_name(chat_id)
                log.info("被加入%s%s：%s（儀表板「修改設定」可以選它當定期回報的群組）",
                         kind, f"「{name}」" if name else "", chat_id)
                if self._allowed(chat_id):
                    self._reply(ev.reply_token, chat_id, [TextMessage(text=HELP_TEXT)])
                return

            if not (isinstance(ev, MessageEvent) and isinstance(ev.message, TextMessageContent)):
                return
            text = normalize(ev.message.text)
            if text in self.s.keywords:
                if not self._allowed(chat_id):
                    log.warning("拒絕：%s 不在 LINE_ALLOWED_IDS 裡", chat_id)
                    return
                log.info("收到「%s」：%s", ev.message.text, chat_id)
                self._report(ev.reply_token, chat_id)
            elif text in self.s.help_keywords and self._allowed(chat_id):
                self._reply(ev.reply_token, chat_id, [TextMessage(text=HELP_TEXT)])
        except Exception:  # noqa: BLE001 — 背景執行緒的錯誤要寫進 log，不能默默消失
            log.exception("處理 LINE 事件時發生錯誤")

    def _track_chat(self, ev, source, chat_id: str) -> None:
        """記住 Bot 的聊天（一對一的好友、群組），定期回報和儀表板按鈕會送到這些地方。"""
        kind = "group" if isinstance(source, GroupSource) else "room" if isinstance(source, RoomSource) else "user"
        label = "好友" if kind == "user" else "群組"
        if isinstance(ev, (LeaveEvent, UnfollowEvent)):
            forget_chat(self.cfg.data_dir, chat_id)
            self._known_chats.discard(chat_id)
            log.info("%s：%s（之後不會再送定期回報）", "被封鎖" if kind == "user" else "被移出群組", chat_id)
            return
        if not isinstance(ev, (JoinEvent, FollowEvent, MessageEvent)) or chat_id in self._known_chats:
            return
        self._known_chats.add(chat_id)
        if remember_chat(self.cfg.data_dir, chat_id, kind):
            log.info("記住%s %s，定期回報會送到這裡", label, chat_id)

    def chat_name(self, chat_id: str) -> str:
        """向 LINE 查群組名稱 / 好友的顯示名稱並記到資料庫（不算訊息額度）；查不到回傳空字串。"""
        self._named.add(chat_id)
        try:
            with ApiClient(self.api_config) as client:
                api = MessagingApi(client)
                if chat_id.startswith("C"):
                    name = api.get_group_summary(chat_id).group_name
                elif chat_id.startswith("U"):
                    name = api.get_profile(chat_id).display_name
                else:
                    return ""  # 多人聊天室（R 開頭）沒有名稱
        except Exception as e:  # noqa: BLE001 — 查不到名稱不影響其他功能
            log.info("查不到 %s 的名稱（%s）", chat_id, e.__class__.__name__)
            return ""
        set_chat_name(self.cfg.data_dir, chat_id, name or "")
        return name or ""

    def fill_chat_names(self) -> None:
        """儀表板顯示前，補查還沒有名稱的聊天（每個聊天每次啟動最多查一次）。"""
        for c in known_chats(self.cfg.data_dir):
            if not c["name"] and c["chat_id"] not in self._named:
                self.chat_name(c["chat_id"])

    def _allowed(self, chat_id: str) -> bool:
        return not self.s.allowed_ids or chat_id in self.s.allowed_ids

    # ---------- 報瓦斯 ----------
    def _report(self, reply_token: str, chat_id: str) -> None:
        out = self._fresh_outcome()
        log.info("結果：%s %s", out.status, out.display or out.text)
        self._reply(reply_token, chat_id, self.build_messages(format_outcome(out, self.s.message), out))

    def _fresh_outcome(self) -> Outcome:
        with self._lock:  # 同時有人問，只截一次圖
            if self._last and time.monotonic() - self._last[0] < REUSE_SEC:
                return self._last[1]
            # 只試一次不重試：回覆權杖有時效，截圖逾時就直接回報失敗
            out = take_reading(self.cfg, retries=0, source="line")
            self._last = (time.monotonic(), out)
            return out

    def _publish_image(self, image: Path) -> str | None:
        """把截圖複製成隨機檔名，讓 LINE 透過公開網址下載。"""
        if not self.public_url or not image.exists():
            return None
        self.public_dir.mkdir(parents=True, exist_ok=True)
        name = f"{datetime.now():%Y%m%d_%H%M%S}_{secrets.token_urlsafe(12)}.jpg"
        (self.public_dir / name).write_bytes(image.read_bytes())
        old = sorted(self.public_dir.glob("*.jpg"))[:-KEEP_PUBLIC_IMAGES]
        for f in old:
            f.unlink(missing_ok=True)
        return f"{self.public_url}/img/{name}"

    def build_messages(self, text: str, out: Outcome) -> list:
        messages: list = [TextMessage(text=text)]
        if self.s.send_image and out.image and out.status != "capture_failed":
            url = self._publish_image(out.image)
            if url:
                messages.append(ImageMessage(original_content_url=url, preview_image_url=url))
        return messages

    def push(self, chat_id: str, messages: list) -> str | None:
        """主動推播。成功回傳 None，失敗回傳錯誤說明。"""
        with ApiClient(self.api_config) as client:
            try:
                MessagingApi(client).push_message(PushMessageRequest(to=chat_id, messages=messages))
                return None
            except ApiException as e:
                return f"{e.status} {(e.body or '')[:200]}"

    # ---------- 送訊息 ----------
    def _reply(self, reply_token: str, chat_id: str, messages: list) -> None:
        with ApiClient(self.api_config) as client:
            api = MessagingApi(client)
            try:
                api.reply_message(ReplyMessageRequest(reply_token=reply_token, messages=messages))
                return
            except ApiException as e:
                log.warning("回覆失敗（%s），改用主動推播：%s", e.status, (e.body or "")[:200])
            # 回覆權杖過期時改用推播（推播會算進 LINE 免費方案的每月則數）
            try:
                api.push_message(PushMessageRequest(to=chat_id, messages=messages))
            except ApiException as e:
                log.error("推播也失敗（%s）：%s", e.status, (e.body or "")[:200])

    # ---------- Webhook 網址 ----------
    def register_webhook(self) -> None:
        endpoint = f"{self.public_url}/callback"
        with ApiClient(self.api_config) as client:
            api = MessagingApi(client)
            # 新通道的 DNS 約 15～20 秒才生效，在那之前 LINE 會回「Invalid webhook endpoint URL」
            for attempt in range(24):
                try:
                    api.set_webhook_endpoint(SetWebhookEndpointRequest(endpoint=endpoint))
                    break
                except ApiException as e:
                    log.info("LINE 還連不到新網址（%s），5 秒後重試", e.status)
                    time.sleep(5)
                except Exception as e:  # noqa: BLE001 — 例如網路或 DNS 暫時不通
                    log.warning("連不到 LINE（%s），5 秒後重試", e.__class__.__name__)
                    time.sleep(5)
            else:
                log.error("設定 LINE Webhook 網址一直失敗，請重新啟動 Bot")
                return
            log.info("已把 LINE Webhook 網址設為 %s", endpoint)
            for attempt in range(12):
                time.sleep(5)
                try:
                    r = api.test_webhook_endpoint(TestWebhookEndpointRequest(endpoint=endpoint))
                except ApiException as e:
                    log.warning("Webhook 測試失敗（%s）", e.status)
                    continue
                if r.success:
                    log.info("✅ LINE 連得到這台電腦了，可以在 LINE 輸入「報瓦斯」")
                    return
                log.info("Webhook 測試第 %d 次尚未成功：%s %s", attempt + 1, r.status_code, r.reason)
            log.error("LINE 一直連不到 Webhook，請確認 LINE Developers 後台的「Use webhook」已開啟")


def create_app(bot: GasBot) -> Flask:
    app = Flask(__name__)

    @app.post("/callback")
    def callback():
        signature = request.headers.get("X-Line-Signature", "")
        try:
            bot.handle_webhook(request.get_data(as_text=True), signature)
        except InvalidSignatureError:
            abort(400)
        return "OK"

    @app.get("/img/<name>")
    def image(name: str):
        if not IMAGE_NAME.match(name):
            abort(404)
        return send_from_directory(bot.public_dir, name, mimetype="image/jpeg")

    @app.get("/")
    def health():
        return "gas bot ok"

    return app


def start_cloudflared(port: int, timeout: float = 30) -> tuple[subprocess.Popen, str]:
    """開 Cloudflare 臨時通道，回傳 (程序, 公開網址)。"""
    try:
        proc = subprocess.Popen(
            ["cloudflared", "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    except FileNotFoundError:
        raise SystemExit("找不到 cloudflared，請先執行：brew install cloudflared") from None

    found: list[str] = []
    failed: list[str] = []
    ready = threading.Event()

    def drain() -> None:  # 一直讀 cloudflared 的輸出，避免管線塞滿
        assert proc.stderr is not None
        for line in proc.stderr:
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
            if m and m.group(0) == "https://api.trycloudflare.com":  # 那是錯誤訊息裡的 API 網址，不是通道
                m = None
            if not found and m:
                found.append(m.group(0))
                ready.set()
            elif "provisioning failed" in line:  # 例如 429：短時間內開太多臨時通道
                failed.append(line.strip())
                ready.set()
            if "ERR" in line:
                log.debug("cloudflared: %s", line.strip())

    threading.Thread(target=drain, daemon=True).start()
    if not ready.wait(timeout) or not found:
        proc.terminate()
        raise TunnelError(failed[0] if failed else f"cloudflared 在 {timeout:.0f} 秒內沒有給出公開網址")
    return proc, found[0]


class TunnelError(RuntimeError):
    pass


def start_tunnel_with_retry(port: int) -> tuple[subprocess.Popen, str]:
    """開臨時通道失敗時（例如被 Cloudflare 暫時限制）等一下再試。"""
    waits = [60, 120, 300, 600, 900]
    for attempt, wait in enumerate([0, *waits]):
        if wait:
            log.warning("%d 秒後重試開通道（第 %d 次）", wait, attempt + 1)
            time.sleep(wait)
        try:
            return start_cloudflared(port)
        except TunnelError as e:
            log.warning("開 Cloudflare 臨時通道失敗：%s", e)
    raise SystemExit("一直開不了 Cloudflare 臨時通道，請檢查網路或稍後再啟動")


def _ensure_port_free(port: int) -> None:
    """Bot 已經在跑（port 被佔用）時直接結束，不要先開通道、改 LINE 的 Webhook 網址。"""
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            raise SystemExit(f"port {port} 已經有程式在用，Bot 可能已經在執行了（同一時間只能跑一個）。\n"
                             f"查看是誰：lsof -iTCP:{port} -sTCP:LISTEN")


def _run_htgas_sync(cfg: Config) -> None:
    """排程完順便查欣泰帳單；放在背景執行緒，不擋主流程、錯誤只記 log。"""
    def job():
        try:
            from . import htgas
            htgas.run_sync(cfg)
        except Exception:  # noqa: BLE001
            log.exception("欣泰帳單查詢執行緒錯誤")
    threading.Thread(target=job, daemon=True, name="htgas-sync").start()


def start_background_services(cfg: Config, bot: "GasBot | None" = None, reporter=None) -> None:
    """每日排程 + 網頁儀表板（不論有沒有開 LINE Bot 都會跑）。"""
    from werkzeug.serving import make_server

    from .dashboard import Services, create_dashboard
    from .scheduler import DailyScheduler, LearnScheduler

    from .weekly import WeeklyReporter
    weekly = WeeklyReporter(cfg)
    log.info(weekly.describe())

    def on_scheduled(out):
        if reporter:
            reporter.on_scheduled_reading(out)  # LINE 定期回報（雙月 24 日）
        weekly.on_report_day(out)  # 同一份回報也發到 Discord（要在 LINE 之後，才知道 LINE 有沒有發出去）
        weekly.on_scheduled_reading(out)  # Discord 週報（週一）
        _run_htgas_sync(cfg)  # 順便去欣泰拉帳單歷史（一天一次就好）

    scheduler = DailyScheduler(cfg, on_scheduled, on_catch_up=weekly.on_scheduled_reading)
    scheduler.start()
    LearnScheduler(cfg).start()

    d = load_section("dashboard")
    if not d.get("enabled", True):
        return
    host, port = str(d.get("host", "0.0.0.0")), int(d.get("port", 8788))
    _ensure_port_free(port)
    services = Services(cfg=cfg, scheduler=scheduler, bot=bot, reporter=reporter, weekly=weekly)
    server = make_server(host, port, create_dashboard(cfg, services), threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True, name="dashboard").start()
    log.info("📊 儀表板：http://127.0.0.1:%d%s", port,
             "（其他裝置請用這台機器的區域網路 IP）" if host == "0.0.0.0" else "")


def setup_logging(cfg: Config) -> None:
    """同時印在畫面上（docker logs 看得到）和寫進 data/gas.log（儀表板的「執行紀錄」看得到）。"""
    from logging.handlers import RotatingFileHandler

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


def run_bot(cfg: Config, use_tunnel: bool = True, use_line: bool = True) -> int:
    setup_logging(cfg)
    if not use_line:
        start_background_services(cfg)
        log.info("只跑每日排程和儀表板（沒有 LINE Bot），按 Ctrl+C 結束")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return 0

    settings = load_line_settings()
    _ensure_port_free(settings.port)
    bot = GasBot(cfg, settings)
    from .report import Reporter
    reporter = Reporter(bot)
    log.info(reporter.describe())
    start_background_services(cfg, bot, reporter)
    if not settings.allowed_ids:
        log.warning("沒有設定 LINE_ALLOWED_IDS：任何加 Bot 好友的人都能查詢。"
                    "群組 ID 會在 Bot 被加入群組時印在這裡，填進 .env 就能限制")

    tunnel = None
    if not bot.public_url and use_tunnel:
        tunnel, bot.public_url = start_tunnel_with_retry(settings.port)
        log.info("Cloudflare 臨時通道：%s", bot.public_url)
    if bot.public_url:
        threading.Thread(target=bot.register_webhook, daemon=True).start()
    else:
        log.warning("沒有公開網址，LINE 送不進來（只適合本機測試）")

    try:
        create_app(bot).run(host="127.0.0.1", port=settings.port, threaded=True)
    finally:
        if tunnel:
            tunnel.terminate()
    return 0
