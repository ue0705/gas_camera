"""連續讀取（儀表板「連續讀 30 分鐘」）：每分鐘一筆、共 30 筆，結束時算出這段的用量和氣費。
進行中再按一次就多 30 筆，最多 360 筆（6 小時），整段算一個小計。

全程不用人確認：
- 中間的筆數讀不好不重拍，一分鐘後就有下一筆。只有第一筆和最後一筆會重拍，因為小計就是這兩筆相減。
  多半是數字剛好轉到一半，隔幾秒就好。重拍前那幾次不留在讀數紀錄。
- 提早結束時，當場再讀一筆當最後一筆，用量才會算到按下去的那一刻。
- 結束時整串一起看：瓦斯表只會往前走、速度也有上限，挑出彼此接得上的最長一串。
  接不上的是讀錯，標成誤讀；前後兩筆度數相同時，中間沒讀到的就是同一個度數，直接補上。
- 小計 = 接得上的最後一筆 − 第一筆，所以中間有幾筆沒讀到也不影響。
"""

import logging
import re
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime

from .billing import load_billing
from .config import Config
from .learn import forget
from .reading import Outcome, take_reading
from .storage import (Record, add_boost, add_boost_shot, boost_rows, delete_record, finish_boost, list_boosts,
                      prior_ok_before, set_boost_planned, settle_record)

log = logging.getLogger("gas_bot")

SOURCE = "boost"
SHOTS = 30              # 按一次幾筆
MAX_SHOTS = 360         # 加到最多幾筆（6 小時）
INTERVAL_SEC = 60
MAX_ATTEMPTS = 4        # 第一筆、最後一筆最多拍幾次（正常一次約 5 秒）
RETRY_WAIT_SEC = 4      # 重拍前等幾秒，讓數字轉過去
ATTEMPT_WINDOW_SEC = 40  # 這一分鐘過了這麼久就不再重拍
CAPTURE_TIMEOUT_SEC = 20  # 比平常短：卡住的串流不能吃掉後面好幾分鐘

# 家用表（G4）滿載每小時 6 度 = 每分鐘 0.1 度；實測洗澡時每分鐘 0.02～0.03 度
MAX_PER_MIN = 0.10
TOL = 0.011             # 最後一位轉到一半，可能差 0.01


def raw_text(out: Outcome) -> str:
    """畫面上讀到的度數，還沒套合理性檢查。讀不清楚的位數是 ?；整數沒讀出來就是空字串。"""
    if out.value is None or out.decimal_reading is None:
        return ""
    return f"{out.value}.{out.decimal_reading.text}"


def raw_number(raw: str) -> float | None:
    return float(raw) if re.fullmatch(r"\d+\.\d+", raw or "") else None


def fits(t0: datetime, v0: float, t1: datetime, v1: float) -> bool:
    """t1 的 v1 接在 t0 的 v0 後面合不合理：沒有倒退，也沒有快過瓦斯表的極限。"""
    minutes = max(0.0, (t1 - t0).total_seconds() / 60)
    return -TOL <= v1 - v0 <= MAX_PER_MIN * minutes + 2 * TOL


def longest_chain(points: list[tuple[datetime, float]]) -> list[int]:
    """彼此接得上的最長一串，回傳索引。"""
    # 最多 360 筆、每 10 秒算一次：先把時間換成分鐘，只記長度和前一筆，不要每步複製整串
    pts = [((t - points[0][0]).total_seconds() / 60, v) for t, v in points]
    size: list[int] = []
    back: list[int] = []
    for i, (t, v) in enumerate(pts):
        n, p = 0, -1
        for j in range(i):
            if size[j] > n:
                tj, vj = pts[j]
                if -TOL <= v - vj <= MAX_PER_MIN * max(0.0, t - tj) + 2 * TOL:  # 同 fits()
                    n, p = size[j], j
        size.append(n + 1)
        back.append(p)
    i = max(range(len(size)), key=size.__getitem__, default=-1)
    chain = []
    while i >= 0:
        chain.append(i)
        i = back[i]
    return chain[::-1]


@dataclass
class Shot:
    seq: int
    rec: Record
    raw: str

    @property
    def time(self) -> datetime:
        return datetime.fromisoformat(self.rec.time)

    @property
    def value(self) -> float | None:
        """拿來算小計的度數。手動改過的以手動為準；標成誤讀的不用。"""
        if self.rec.status == "rejected":
            return None
        if self.rec.edited_at or (self.rec.status == "ok" and self.rec.decimals and "?" not in self.rec.decimals):
            return self.rec.number
        return raw_number(self.raw)


def load_shots(cfg: Config, boost_id: int) -> list[Shot]:
    return [Shot(seq, rec, raw) for seq, rec, raw in boost_rows(cfg.data_dir, boost_id)]


def chain_of(shots: list[Shot]) -> list[Shot]:
    """接得上的那一串。不到讀到的一半以上就不可信，回空的。"""
    known = [s for s in shots if s.value is not None]
    picked = [known[i] for i in longest_chain([(s.time, s.value) for s in known])]  # type: ignore[misc]
    return picked if len(picked) * 2 > len(known) else []


def subtotal(shots: list[Shot], price: float | None) -> dict | None:
    chain = chain_of(shots)
    if len(chain) < 2:
        return None
    first, last = chain[0], chain[-1]
    used = max(0.0, round(last.value - first.value, 2))  # type: ignore[operator]
    return {"used": used, "cost": None if price is None else round(used * price, 1), "price": price,
            "from": f"{first.value:.2f}", "to": f"{last.value:.2f}",
            "from_time": first.rec.time, "to_time": last.rec.time,
            "from_seq": first.seq, "to_seq": last.seq,
            "minutes": round((last.time - first.time).total_seconds() / 60), "good": len(chain)}


def settle(cfg: Config, boost_id: int) -> None:
    """整串讀完後，把讀錯的標成誤讀、被誤擋的改回成功、可以確定的補上。手動改過的不動。"""
    shots = load_shots(cfg, boost_id)
    chain = chain_of(shots)
    if len(chain) < 2:
        return
    prior = prior_ok_before(cfg.data_dir, shots[0].rec.time)
    # 整串比開始前那筆成功讀數還小：不知道誰錯，狀態留給平常的檢查，小計照算
    trusted = prior is None or prior.number is None or chain[0].value >= prior.number - 0.05  # type: ignore[operator]
    in_chain = {s.seq for s in chain}
    for s in shots:
        if s.rec.edited_at or s.rec.id is None or s.rec.status == "rejected":
            continue
        if s.seq in in_chain:
            full = s.rec.decimals and "?" not in s.rec.decimals
            if trusted and not (s.rec.status == "ok" and full):
                settle_record(cfg.data_dir, s.rec.id, "ok", s.value, "連續讀取前後接得上，改成成功")
            continue
        if s.value is not None:
            settle_record(cfg.data_dir, s.rec.id, "rejected", None, "跟連續讀取的前後幾筆接不上，判定誤讀")
            continue
        before = next((c.value for c in reversed(chain) if c.seq < s.seq), None)
        after = next((c.value for c in chain if c.seq > s.seq), None)
        if trusted and before is not None and before == after:
            settle_record(cfg.data_dir, s.rec.id, "ok", before, "前後兩筆度數相同，直接補上")


def boost_payload(cfg: Config) -> dict:
    """儀表板用：進行中的進度，以及每一次的小計（掛在那次最後一筆讀數上）。"""
    running, sums = None, {}
    for b in list_boosts(cfg.data_dir):
        shots = load_shots(cfg, b["id"])
        info = {"id": b["id"], "state": b["state"], "started_at": b["started_at"], "planned": b["planned"],
                "done": shots[-1].seq if shots else 0, "kept": len(shots),
                "last": shots[-1].rec.display if shots else "", "subtotal": subtotal(shots, b["price"])}
        if b["state"] == "running":
            running = info
        elif shots:
            sums[shots[-1].rec.id] = info
    return {"enabled": cfg.decimal is not None, "running": running, "sums": sums, "step": SHOTS, "max": MAX_SHOTS}


class Booster:
    """同一時間只跑一次。take、sleep 可以換掉，測試不用真的等 30 分鐘。"""

    def __init__(self, cfg: Config, take=take_reading, shots: int = SHOTS, interval_sec: float = INTERVAL_SEC,
                 retry_wait_sec: float = RETRY_WAIT_SEC):
        self.cfg = replace(cfg, timeout_sec=min(cfg.timeout_sec, CAPTURE_TIMEOUT_SEC))
        self.take, self.shots, self.interval_sec, self.retry_wait_sec = take, shots, interval_sec, retry_wait_sec
        self._lock = threading.Lock()
        self._boost_id = 0
        self._planned = 0       # 這次預計幾筆，進行中可以加
        self._closing = False   # 最後一筆讀完、正在收尾，不能再加
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def recover(self) -> None:
        """程式重啟時，把上次跑到一半的收尾。已經讀到的照樣算小計。"""
        for b in list_boosts(self.cfg.data_dir):
            if b["state"] == "running":
                settle(self.cfg, b["id"])
                finish_boost(self.cfg.data_dir, b["id"], "interrupted")
                log.warning("連續讀取：程式重啟，%s 開始的那次提早結束", b["started_at"])

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        with self._lock:
            if self.running:
                return False
            self._stop.clear()
            self._planned, self._closing = self.shots, False
            bill = load_billing()
            boost_id = add_boost(self.cfg.data_dir, self.shots, bill.price if bill else None)
            self._thread = threading.Thread(target=self._run, args=(boost_id,), daemon=True, name="boost")
            self._boost_id = boost_id
            self._thread.start()
            return True

    def extend(self) -> int | None:
        """進行中再加一輪，回傳加完預計幾筆。已經到上限、或正在收尾就回 None。"""
        with self._lock:
            if not self.running or self._closing or self._stop.is_set() or self._planned >= MAX_SHOTS:
                return None
            planned = min(MAX_SHOTS, self._planned + self.shots)
            set_boost_planned(self.cfg.data_dir, self._boost_id, planned)
            self._planned = planned
        log.info("連續讀取：加時，共 %d 筆", planned)
        return planned

    def _has_next(self, seq: int) -> bool:
        """還有沒有第 seq 筆。沒有就鎖住不能再加，避免加了卻沒人讀。"""
        with self._lock:
            self._closing = seq > self._planned
            return not self._closing

    def stop(self) -> bool:
        if not self.running:
            return False
        self._stop.set()
        return True

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def _run(self, boost_id: int) -> None:
        log.info("連續讀取：開始，每 %g 秒一筆，共 %d 筆", self.interval_sec, self.shots)
        begin = time.monotonic()
        prev: tuple[datetime, float] | None = None
        try:
            seq = 0
            while self._has_next(seq + 1):
                seq += 1
                if self._stop.wait(max(0.0, begin + (seq - 1) * self.interval_sec - time.monotonic())):
                    self._safe_one(boost_id, seq, prev, MAX_ATTEMPTS)  # 提早結束：補一筆收尾
                    break
                attempts = MAX_ATTEMPTS if seq in (1, self._planned) else 1
                got = self._safe_one(boost_id, seq, prev, attempts)
                if got and (prev is None or fits(*prev, *got)):  # 接不上的不當下一筆的比較基準
                    prev = got
        finally:
            try:
                settle(self.cfg, boost_id)
            except Exception:  # noqa: BLE001
                log.exception("連續讀取：收尾時發生錯誤")
            finish_boost(self.cfg.data_dir, boost_id, "stopped" if self._stop.is_set() else "done")
            log.info("連續讀取：結束，小計 %s", subtotal(load_shots(self.cfg, boost_id), None))

    def _safe_one(self, boost_id: int, seq: int, prev: tuple[datetime, float] | None,
                  attempts: int) -> tuple[datetime, float] | None:
        try:
            return self._one(boost_id, seq, prev, attempts)
        except Exception:  # noqa: BLE001 — 一筆出錯不能讓整串停掉
            log.exception("連續讀取：第 %d 筆發生錯誤", seq)
            return None

    def _one(self, boost_id: int, seq: int, prev: tuple[datetime, float] | None,
             attempts: int) -> tuple[datetime, float] | None:
        """讀一筆，最多拍 attempts 次。回傳 (時間, 度數)，沒讀到就 None。"""
        t0 = time.monotonic()
        kept: Outcome | None = None
        doubted: float | None = None  # 上一次重拍前讀到、但跟前一筆接不上的度數
        for attempt in range(1, attempts + 1):
            out = self.take(self.cfg, retries=0, source=SOURCE)
            value = raw_number(raw_text(out))
            good = value is not None and (
                prev is None or fits(*prev, out.time, value)
                or (doubted is not None and abs(value - doubted) <= TOL))  # 重拍還是一樣：錯的是前一筆
            if kept is not None:
                # 新的讀到比較多就換掉舊的，否則丟掉新的
                worse, kept = (out, kept) if self._rank(out) < self._rank(kept) else (kept, out)
                self._discard(worse)
            else:
                kept = out
            if good or attempt == attempts or time.monotonic() - t0 > ATTEMPT_WINDOW_SEC:
                break
            log.info("連續讀取：第 %d 筆讀到 %s，重拍", seq, raw_text(out) or out.text or out.status)
            if value is not None:  # 接不上的不能留著，不然重拍那次會被拿去跟它比
                doubted = value
                self._discard(out)
                kept = None if kept is out else kept
            time.sleep(self.retry_wait_sec)
        if kept is None or kept.record_id is None:
            return None
        raw = raw_text(kept)
        add_boost_shot(self.cfg.data_dir, boost_id, seq, kept.record_id, raw)
        value = raw_number(raw)
        return None if value is None else (kept.time, value)

    @staticmethod
    def _rank(out: Outcome) -> int:
        if raw_number(raw_text(out)) is not None:
            return 3
        return 2 if out.value is not None else 0 if out.status == "capture_failed" else 1

    def _discard(self, out: Outcome) -> None:
        if out.record_id is not None:
            delete_record(self.cfg.data_dir, out.record_id)
            forget(self.cfg.templates_dir, f"{out.time:%Y%m%d_%H%M%S}")  # 那次自動學的樣本也不要
