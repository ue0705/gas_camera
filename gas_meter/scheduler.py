"""排程讀表：預設每小時整點一筆（[schedule] interval_min），也可退回每天固定時刻。

- 每個時段最多一筆成功或待確認的讀數；同一天的其他時段仍會讀，不會被「今天已經有紀錄」擋掉
- 截圖失敗會在這個時段內重試。重試若會跨到下一個時段（截圖約 35～60 秒）就停止，避免兩筆疊在一起
- 啟動時若這個時段還沒有紀錄，會補讀一次（只補現在這個時段，補不回已經過去的度數）
- 週報、欣泰帳單、自報度數不在這裡發；讀完後把 ScheduledRun 交給 app.py，由那邊決定要不要做（每週 / 每天 / 每期各一次）
"""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from .config import Config, load_section
from .reading import Outcome, take_reading
from .storage import boost_running, latest_slot_reading, schedule_reading_times

log = logging.getLogger("gas_bot")
SOURCE = "schedule"

# 一次截圖在不穩的 Wi-Fi 上可能要 35～60 秒。重試前用這個當預算，避免下一輪開始時已經踏進下一個時段。
CAPTURE_BUDGET_SEC = 70


def _parse_times(values: list[str]) -> list[tuple[int, int]]:
    out = []
    for v in values:
        h, m = v.strip().split(":")
        out.append((int(h), int(m)))
    return sorted(out)


def anchor_hm(times: list[tuple[int, int]]) -> tuple[int, int]:
    """副作用（週報、查帳單、自報度數）的參考時刻：最接近中午 12:00 的那個，一樣近取較早的。"""
    if not times:
        return 12, 0
    return min(times, key=lambda hm: (abs(hm[0] * 60 + hm[1] - 12 * 60), hm[0] * 60 + hm[1]))


def slot_start(now: datetime, interval_min: int) -> datetime:
    """now 所在的時段起點（從當地午夜往後，每 interval_min 分鐘一格）。"""
    if interval_min <= 0:
        raise ValueError("interval_min 必須 > 0")
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    minutes = int((now - midnight).total_seconds() // 60)
    return midnight + timedelta(minutes=(minutes // interval_min) * interval_min)


def daily_slot(now: datetime, times: list[tuple[int, int]]) -> tuple[datetime, datetime]:
    """每天固定時刻模式：包含 now 的那一段 [開始, 下一個時刻)。"""
    candidates: list[datetime] = []
    for delta in (-1, 0, 1):
        day = now.date() + timedelta(days=delta)
        for h, m in times:
            candidates.append(datetime(day.year, day.month, day.day, h, m))
    candidates.sort()
    start = candidates[0]
    for t in candidates:
        if t <= now:
            start = t
    end = next(t for t in candidates if t > start)
    return start, end


def attempts_that_fit(slot_sec: int, retry_interval_sec: int, requested: int,
                      capture_sec: int = CAPTURE_BUDGET_SEC) -> int:
    """一個時段裡最多能完整跑完幾次（含第一次）。下一輪若會超過時段結尾就不算。"""
    requested = max(1, requested)
    n = 1
    while n < requested:
        start_offset = n * (capture_sec + retry_interval_sec)
        if start_offset + capture_sec > slot_sec:
            break
        n += 1
    return n


def retry_would_overlap(now: datetime, slot_end: datetime, retry_interval_sec: int,
                        capture_sec: int = CAPTURE_BUDGET_SEC) -> bool:
    """先等 retry_interval 再截一輪的話，會不會做到下一個時段開始之後。"""
    return now + timedelta(seconds=retry_interval_sec + capture_sec) > slot_end


def slot_reaches_anchor(slot_start_at: datetime, hour: int, minute: int) -> bool:
    """這個時段的起點是否已經到了（或過了）當天的參考時刻。午夜的時段不算「過了中午」。"""
    anchor = slot_start_at.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return slot_start_at >= anchor


def recent_windows(start: datetime, end: datetime, interval_min: int,
                   times: list[tuple[int, int]], n: int) -> list[tuple[datetime, datetime]]:
    """含目前這一格、往前共 n 格，舊到新。"""
    windows: list[tuple[datetime, datetime]] = []
    cur_s, cur_e = start, end
    for _ in range(max(1, n)):
        windows.append((cur_s, cur_e))
        if interval_min > 0:
            cur_e = cur_s
            cur_s = cur_s - timedelta(minutes=interval_min)
        else:
            cur_s, cur_e = daily_slot(cur_s - timedelta(seconds=1), times)
    windows.reverse()
    return windows


def trailing_misses(done_oldest_first: list[bool]) -> int:
    """從最新一格往回數，連續幾個時段沒有成功或待確認的讀數。"""
    n = 0
    for done in reversed(done_oldest_first):
        if done:
            break
        n += 1
    return n


def streak_for_windows(windows: list[tuple[datetime, datetime]], reading_times: list[datetime]) -> int:
    flags = [any(a <= t < b for t in reading_times) for a, b in windows]
    return trailing_misses(flags)


@dataclass(frozen=True)
class SideEffectPlan:
    """這一次排程讀完之後，哪些副作用可以做。被略過的時段不會被當成讀數失敗。"""
    weekly: bool = False
    bill_sync: bool = False
    submit_reading: int | None = None
    submit_warning: bool = False
    failure_alert: bool = False


def plan_side_effects(*, slot_start_at: datetime, anchor: tuple[int, int],
                      weekday_is_report_day: bool, weekly_already_sent: bool,
                      bill_checked_today: bool, is_submit_day: bool, already_submitted: bool,
                      reading_int: int | None, skipped: bool, pending: bool,
                      failure_streak: int, alert_after: int,
                      failure_alert_sent: bool, submit_warning_sent: bool,
                      submit_closed_today: bool = False) -> SideEffectPlan:
    reached = slot_reaches_anchor(slot_start_at, anchor[0], anchor[1])
    weekly = bool(reached and weekday_is_report_day and not weekly_already_sent)
    bill_sync = bool(reached and not bill_checked_today)
    can_submit = is_submit_day and not already_submitted and not submit_closed_today
    submit = reading_int if reached and can_submit and reading_int is not None else None
    hard_fail = (not skipped) and (not pending) and reading_int is None
    submit_warning = bool(
        reached and can_submit and submit is None
        and hard_fail and not submit_warning_sent
        and alert_after > 0 and failure_streak >= alert_after)
    # 週報本身會帶失敗說明；自報度數的那則提醒也已經講了讀表失敗。不要再各發一則。
    failure_alert = bool(
        hard_fail and not failure_alert_sent and not weekly and not submit_warning
        and alert_after > 0 and failure_streak >= alert_after)
    return SideEffectPlan(weekly, bill_sync, submit, submit_warning, failure_alert)


def execute_slot(*, attempts: int, retry_interval_sec: int, slot_end: datetime,
                 take: Callable[[], Outcome | None], sleep: Callable[[float], None],
                 now: Callable[[], datetime],
                 capture_sec: int = CAPTURE_BUDGET_SEC,
                 stop: Callable[[], bool] | None = None) -> Outcome | None:
    """在一個時段裡讀表，失敗就重試，但不會把重試排進下一個時段。"""
    out: Outcome | None = None
    attempt = 0
    for attempt in range(1, max(1, attempts) + 1):
        if stop and stop():
            break
        try:
            out = take()
        except Exception:  # noqa: BLE001 — 排程執行緒不能因為一次錯誤就停掉
            log.exception("排程讀數時發生錯誤")
            out = None
        if out is not None and out.ok:
            log.info("排程：✅ %s m³（第 %d 次）", out.display, attempt)
            return out
        if out is not None and out.status == "pending":
            log.warning("排程：⚠️ 讀到 %s m³，但%s，標成待確認", out.display, out.problem)
            return out
        if out is not None and out.status == "suspect":
            log.warning("排程：⚠️ 讀到 %s m³，但%s，標成可疑（不重試）", out.display, out.problem)
            return out
        if attempt >= attempts or retry_would_overlap(now(), slot_end, retry_interval_sec, capture_sec):
            break
        wait_min = max(1, retry_interval_sec // 60)
        status = out.status if out else "error"
        log.warning("排程：第 %d 次失敗（%s），%d 分鐘後重試", attempt, status, wait_min)
        sleep(retry_interval_sec)
    if attempt:
        log.error("排程：這個時段試了 %d 次都失敗", attempt)
    return out


@dataclass(frozen=True)
class ScheduledRun:
    outcome: Outcome | None
    slot_start: datetime
    slot_end: datetime
    skipped: bool
    failure_streak: int


class DailyScheduler(threading.Thread):
    def __init__(self, cfg: Config, on_done: Callable[[ScheduledRun], None] | None = None):
        """on_done：一個時段讀完（含略過、含重試）後呼叫。補讀和準時到點走同一條。"""
        super().__init__(daemon=True, name="meter-scheduler")
        self.on_done = on_done
        self.cfg = cfg
        self._changed = threading.Event()
        self._last_attempt: datetime | None = None
        self.reload(notify=False)

    def reload(self, notify: bool = True) -> None:
        """重新讀 config.toml [schedule]（儀表板改設定後呼叫）。"""
        s = load_section("schedule")
        self.enabled = bool(s.get("enabled", True))
        self.times = _parse_times(s.get("daily_times", ["12:00"])) or [(12, 0)]
        self.interval_min = max(0, int(s.get("interval_min", 60)))
        self.retries = max(0, int(s.get("retry_count", 6)))
        self.retry_interval_sec = max(60, int(s.get("retry_interval_min", 5)) * 60)
        self.catch_up = bool(s.get("catch_up", True))
        self.alert_after = max(0, int(s.get("failure_alert_after", 3)))
        self.capture_budget = max(1, int(s.get("capture_budget_sec", CAPTURE_BUDGET_SEC)))
        self._last_attempt = None
        self._last_notified: datetime | None = None
        self._stop_retries = False
        if notify:
            log.info("排程設定已更新：%s", self.describe())
            self._changed.set()

    @property
    def anchor(self) -> tuple[int, int]:
        return anchor_hm(self.times)

    def describe(self) -> str:
        h, m = self.anchor
        retry_min = self.retry_interval_sec // 60
        if self.interval_min > 0:
            slot_sec = self.interval_min * 60
            tries = attempts_that_fit(slot_sec, self.retry_interval_sec, self.retries + 1, self.capture_budget)
            return (f"每 {self.interval_min} 分鐘自動讀一次（對齊整點；失敗每 {retry_min} 分鐘重試，"
                    f"一個時段最多 {tries} 次）。週報 / 查帳單 / 自報度數在 {h:02d}:{m:02d} 之後各做一次")
        times = "、".join(f"{hh:02d}:{mm:02d}" for hh, mm in self.times)
        return (f"每天 {times} 自動讀一次（失敗每 {retry_min} 分鐘重試，最多 {self.retries} 次）。"
                f"副作用接在 {h:02d}:{m:02d} 那次")

    def current_slot(self, now: datetime) -> tuple[datetime, datetime]:
        if self.interval_min > 0:
            start = slot_start(now, self.interval_min)
            return start, start + timedelta(minutes=self.interval_min)
        return daily_slot(now, self.times)

    def next_run(self, now: datetime) -> datetime:
        """下一個時段的起點（嚴格晚於 now）。給儀表板顯示用。"""
        if self.interval_min > 0:
            start = slot_start(now, self.interval_min)
            nxt = start + timedelta(minutes=self.interval_min)
            return nxt if nxt > now else nxt + timedelta(minutes=self.interval_min)
        start, end = daily_slot(now, self.times)
        return end if end > now else end

    def _slot_done(self, start: datetime, end: datetime) -> bool:
        return latest_slot_reading(self.cfg.data_dir, start, end, SOURCE) is not None

    def _streak(self, start: datetime, end: datetime) -> int:
        windows = recent_windows(start, end, self.interval_min, self.times, max(self.alert_after, 1) + 8)
        since = windows[0][0]
        times = schedule_reading_times(self.cfg.data_dir, since, end, SOURCE)
        return streak_for_windows(windows, times)

    def _execute(self, start: datetime, end: datetime) -> ScheduledRun:
        if self._slot_done(start, end):
            log.info("排程：%s 這個時段已經有紀錄，略過", start.strftime("%m/%d %H:%M"))
            return ScheduledRun(None, start, end, skipped=True, failure_streak=0)
        slot_sec = max(1, int((end - start).total_seconds()))
        attempts = attempts_that_fit(slot_sec, self.retry_interval_sec, self.retries + 1, self.capture_budget)
        if attempts < self.retries + 1:
            log.info("排程：這個時段只有 %d 分鐘，重試收到 %d 次（含第一次），避免跨到下一筆",
                     slot_sec // 60, attempts)

        tried = False

        def take() -> Outcome:
            nonlocal tried
            tried = True
            return take_reading(self.cfg, source=SOURCE)

        def stop() -> bool:
            # 連續讀取每分鐘都在讀，這個時段的重試沒有意義；第一次還是照讀
            return self._stop_retries or (tried and boost_running(self.cfg.data_dir))

        self._stop_retries = False
        out = execute_slot(attempts=attempts, retry_interval_sec=self.retry_interval_sec, slot_end=end,
                           take=take, sleep=self._sleep, now=datetime.now, capture_sec=self.capture_budget,
                           stop=stop)
        streak = 0 if (out is not None and (out.ok or out.status in ("pending", "suspect"))) else self._streak(start, end)
        return ScheduledRun(out, start, end, skipped=False, failure_streak=streak)

    def _finish(self, run: ScheduledRun) -> None:
        if not self.on_done:
            return
        try:
            self.on_done(run)
        except Exception:  # noqa: BLE001
            log.exception("排程後續處理發生錯誤")

    def _sleep(self, seconds: float) -> None:
        """分段睡。改了設定就停下這一輪重試，外圈會照新的間隔重算。"""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self._changed.wait(min(5, max(0.1, deadline - time.monotonic()))):
                self._stop_retries = True
                return

    def run(self) -> None:
        log.info("排程：%s", self.describe() if self.enabled else "已關閉")
        fired = False  # 剛等到時段起點：即使關閉啟動補讀，也要跑這一格
        while True:
            if not self.enabled or (self.interval_min <= 0 and not self.times):
                self._changed.wait()
                self._changed.clear()
                fired = False
                continue
            now = datetime.now()
            start, end = self.current_slot(now)
            done = self._slot_done(start, end)
            should = (not done and self._last_attempt != start and (self.catch_up or fired))
            if should:
                self._last_attempt = start
                self._last_notified = start
                fired = False
                run = self._execute(start, end)
                self._finish(run)
                continue
            # 這個時段已經讀過、但程序可能在副作用之前重啟：補一次（已送過的會被擋掉）
            if done and self._last_notified != start and slot_reaches_anchor(start, *self.anchor):
                self._last_notified = start
                self._finish(ScheduledRun(None, start, end, skipped=True, failure_streak=0))
                continue
            target = self.next_run(now)
            log.info("下一次排程：%s", target.strftime("%m/%d %H:%M"))
            changed = False
            while datetime.now() < target:
                remaining = (target - datetime.now()).total_seconds()
                if self._changed.wait(min(30, max(1, remaining))):
                    self._changed.clear()
                    changed = True
                    break
            if changed:
                fired = False
                continue
            fired = True


class LearnScheduler(threading.Thread):
    """還有整數數字沒學會時，每隔 [learn] interval_hours 小時多讀一次。

    主排程已經比這個密（例如每小時）時不再另外讀：每小時的排程讀數一樣會走 learn.py。
    每天只讀一次時才需要這條，時間錯開整點 30 分，避免和固定時刻撞在一起。
    0～9 都有樣本之後自動停止。
    """

    OFFSET_MIN = 30

    def __init__(self, cfg: Config):
        super().__init__(daemon=True, name="learn-scheduler")
        self.cfg = cfg
        self.hours = cfg.learn.interval_hours

    def missing(self) -> list[int]:
        from .digits import Templates
        return sorted(set(range(10)) - set(Templates(self.cfg.templates_dir).known_digits))

    def schedule_already_dense(self) -> bool:
        interval_min = int(load_section("schedule").get("interval_min", 60) or 0)
        return interval_min > 0 and self.hours > 0 and interval_min <= self.hours * 60

    def next_run(self, now: datetime) -> datetime:
        step = timedelta(hours=self.hours)
        t = now.replace(hour=0, minute=self.OFFSET_MIN, second=0, microsecond=0)
        while t <= now:
            t += step
        return t

    def run(self) -> None:
        if not self.cfg.learn.enabled or self.hours <= 0:
            return
        if self.schedule_already_dense():
            log.info("學習讀數：主排程已經夠密，不再另外多讀（新數字仍會在排程讀數裡學）")
            return
        while True:
            if self.schedule_already_dense():
                log.info("學習讀數：主排程已改成較密的間隔，停止另外多讀")
                return
            missing = self.missing()
            if not missing:
                log.info("學習讀數：0～9 都有樣本了，停止多讀")
                return
            target = self.next_run(datetime.now())
            log.info("學習讀數：還沒學會 %s，下一次 %s", missing, target.strftime("%m/%d %H:%M"))
            while datetime.now() < target:
                time.sleep(min(60, max(1, (target - datetime.now()).total_seconds())))
            try:
                out = take_reading(self.cfg, retries=0, source="learn")
                log.info("學習讀數：%s %s", out.status, out.display or out.text or out.problem.splitlines()[-1])
            except Exception:  # noqa: BLE001 — 背景執行緒不能因為一次錯誤就停掉
                log.exception("學習讀數時發生錯誤")
