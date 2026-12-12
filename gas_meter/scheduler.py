"""每日排程：每天固定時間（預設中午 12:00）讀一次度數並存進資料庫，不會發 LINE。

- 截圖失敗（例如 Wi-Fi 不穩）會每隔幾分鐘重試，直到成功或用完重試次數
- 同一天已經有排程的成功紀錄就不再重讀
- Bot 啟動時如果已經過了今天的排程時間、而且今天還沒有紀錄，會馬上補讀一次
- Mac 睡眠錯過時間的話，醒來後會補讀
"""

import logging
import threading
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta

from .config import Config, load_section
from .reading import Outcome, take_reading
from .storage import has_ok_reading_on

log = logging.getLogger("gas_bot")
SOURCE = "schedule"


def _parse_times(values: list[str]) -> list[tuple[int, int]]:
    out = []
    for v in values:
        h, m = v.strip().split(":")
        out.append((int(h), int(m)))
    return sorted(out)


class DailyScheduler(threading.Thread):
    def __init__(self, cfg: Config, on_scheduled: Callable[[Outcome | None], None] | None = None,
                 on_catch_up: Callable[[Outcome | None], None] | None = None):
        """on_scheduled：排程時間到、讀完（含重試）後呼叫，傳入最後結果。
        on_catch_up：啟動時補讀完呼叫（定期回報不接這個，Discord 週報有接）。"""
        super().__init__(daemon=True, name="daily-scheduler")
        self.on_scheduled = on_scheduled
        self.on_catch_up = on_catch_up
        self.cfg = cfg
        self._changed = threading.Event()
        self.reload(notify=False)

    def reload(self, notify: bool = True) -> None:
        """重新讀 config.toml [schedule]（儀表板改設定後呼叫），馬上套用新的時間。"""
        s = load_section("schedule")
        self.enabled = bool(s.get("enabled", True))
        self.times = _parse_times(s.get("daily_times", ["12:00"]))
        self.retries = int(s.get("retry_count", 6))
        self.interval = int(s.get("retry_interval_min", 5)) * 60
        self.catch_up = bool(s.get("catch_up", True))
        if notify:
            log.info("排程設定已更新：%s", self.describe())
            self._changed.set()

    def describe(self) -> str:
        times = "、".join(f"{h:02d}:{m:02d}" for h, m in self.times)
        return f"每天 {times} 自動讀一次（失敗每 {self.interval // 60} 分鐘重試，最多 {self.retries} 次）"

    def next_run(self, now: datetime) -> datetime:
        for h, m in self.times:
            t = now.replace(hour=h, minute=m, second=0, microsecond=0)
            if t > now:
                return t
        h, m = self.times[0]
        return (now + timedelta(days=1)).replace(hour=h, minute=m, second=0, microsecond=0)

    def run(self) -> None:
        log.info("排程：%s", self.describe() if self.enabled else "已關閉")
        now = datetime.now()
        first = now.replace(hour=self.times[0][0], minute=self.times[0][1], second=0, microsecond=0) \
            if self.times else now
        if self.enabled and self.times and self.catch_up and now > first and not has_ok_reading_on(self.cfg.data_dir, now.date(), SOURCE):
            log.info("今天的排程時間已過、還沒有紀錄，現在補讀一次")
            out = self._job()  # 補讀不觸發 LINE 定期回報
            if self.on_catch_up:
                self.on_catch_up(out)

        while True:
            if not self.enabled or not self.times:
                self._changed.wait()
                self._changed.clear()
                continue
            target = self.next_run(datetime.now())
            log.info("下一次排程：%s", target.strftime("%m/%d %H:%M"))
            # 分段等，Mac 睡眠醒來也能馬上發現已經到點；儀表板改了時間就重新計算
            changed = False
            while datetime.now() < target:
                if self._changed.wait(min(30, max(1, (target - datetime.now()).total_seconds()))):
                    self._changed.clear()
                    changed = True
                    break
            if changed:
                continue
            out = self._job()
            if self.on_scheduled:
                self.on_scheduled(out)

    def _job(self) -> Outcome | None:
        today: date = datetime.now().date()
        if has_ok_reading_on(self.cfg.data_dir, today, SOURCE):
            log.info("排程：今天已經有紀錄，略過")
            return None
        for attempt in range(1, self.retries + 2):
            try:
                out = take_reading(self.cfg, source=SOURCE)
            except Exception:  # noqa: BLE001 — 排程執行緒不能因為一次錯誤就停掉
                log.exception("排程讀數時發生錯誤")
                out = None
            if out is not None and out.ok:
                log.info("排程：✅ %s m³（第 %d 次）", out.display, attempt)
                return out
            if out is not None and out.status == "pending":  # 讀到了，只是數字要再確認：不重試
                log.warning("排程：⚠️ 讀到 %s m³，但%s，標成待確認", out.display, out.problem)
                return out
            status = out.status if out else "error"
            if attempt <= self.retries:
                log.warning("排程：第 %d 次失敗（%s），%d 分鐘後重試", attempt, status, self.interval // 60)
                time.sleep(self.interval)
        log.error("排程：今天重試 %d 次都失敗，請到儀表板查看截圖", self.retries + 1)
        return out


class LearnScheduler(threading.Thread):
    """還有整數數字沒學會時，每隔 [learn] interval_hours 小時多讀一次（不發 LINE）。

    只靠每天中午一次的話，兩次之間常常用掉 1 度以上，個位數會一次跳過兩個沒看過的數字，
    learn.py 就分不出是哪一個。讀得密一點，新數字出現時通常只差 1，就能自動學會。
    0～9 都有樣本之後自動停止。時間錯開整點 30 分，避免和中午的排程撞在一起。
    """

    OFFSET_MIN = 30

    def __init__(self, cfg: Config):
        super().__init__(daemon=True, name="learn-scheduler")
        self.cfg = cfg
        self.hours = cfg.learn.interval_hours

    def missing(self) -> list[int]:
        from .digits import Templates
        return sorted(set(range(10)) - set(Templates(self.cfg.templates_dir).known_digits))

    def next_run(self, now: datetime) -> datetime:
        step = timedelta(hours=self.hours)
        t = now.replace(hour=0, minute=self.OFFSET_MIN, second=0, microsecond=0)
        while t <= now:
            t += step
        return t

    def run(self) -> None:
        if not self.cfg.learn.enabled or self.hours <= 0:
            return
        while True:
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
