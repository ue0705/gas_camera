"""讀數合理性檢查（不用 AI，只用過去的讀數）。

規則：
1. 瓦斯表只會增加：整數比上次確認的讀數小 → 待確認。
   只有小數比上次小（整數相同）→ 多半是小數讀錯，這次的小數不採用，只記整數。
2. 增加量要合理：依過去每天的用量，算出「這段時間最多可能用多少」。
   - 平日、週六日分開算（週末通常用比較多）
   - 資料還不夠（warmup_days 天以內）時用寬鬆上限 loose_per_day
   - 間隔按實際時數比例；不到一天時另外至少留 1 度給煮飯、洗澡，
     但不把每個小時都放大成一整天（每小時的正常增量是 0 或 0.0x，零增量也不算異常）
   超過 → 待確認。超過 [meter] max_increase → 一定是誤讀（rejected）。
3. 待確認的讀數不拿來當比較基準。之後：
   - 有一筆合理的新讀數，而且待確認的那筆夾在中間 → 證實，改成 ok；夾不進去 → 判定誤讀
   - 連續 3 筆待確認的讀數彼此接得上（而且跨了 min_span_hours 小時以上）→ 一起證實。
     如果它們都比原本的基準小，代表原本的基準才是錯的，基準改成誤讀。
   - 也可以在儀表板手動按「正確」或「誤讀」
精度：只讀到整數的讀數代表 [n, n+1)，讀到一位小數代表 [n.d, n.d+0.1)，比較時都用區間，不會因為少讀小數而誤判。
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from .config import CheckSettings
from .storage import Record

TOL = 0.015          # 小數比對的容許誤差（滾輪轉到一半時可能差一點）
MIN_SPAN_HOURS = 6   # 3 筆待確認讀數要跨這麼多小時才自動證實（避免同一個誤讀連拍 3 次就被當真）
NOON = 12
# 兩筆讀數不到一天時，除了按時數比例，再至少留這麼多度給煮飯、洗澡的尖峰。
# 不把整段放大成「一整天的額度」：每小時一筆時，放大成一天會讓每個小時都放行將近一天的用量。
# 1 度遠高於正常的每小時增量（多半是 0 或 0.0x），零增量也不會被當成異常。
SHORT_SPIKE_M3 = 1.0


def low(r: Record) -> float:
    return r.number  # type: ignore[return-value]


def high(r: Record) -> float:
    return r.number + r.resolution  # type: ignore[operator]


def _t(r: Record) -> datetime:
    return datetime.fromisoformat(r.time)


def _weekend_hours(t0: datetime, t1: datetime) -> float:
    """t0 ~ t1 之間落在週六日的小時數。"""
    hours = 0.0
    cur = t0
    while cur < t1:
        nxt = min(t1, datetime.combine(cur.date() + timedelta(days=1), datetime.min.time()))
        if cur.weekday() >= 5:
            hours += (nxt - cur).total_seconds() / 3600
        cur = nxt
    return hours


@dataclass
class Caps:
    weekday: float   # 平日每天最多幾度
    weekend: float   # 週六日每天最多幾度
    samples: int     # 用了幾天的歷史用量
    warming: bool    # 還在累積資料（用寬鬆上限）

    def describe(self) -> str:
        if self.warming:
            return f"資料累積中（{self.samples} 天），先用寬鬆上限每天 {self.weekday:g} 度"
        return f"依過去 {self.samples} 天用量：平日每天最多 {self.weekday:.2f} 度、週六日 {self.weekend:.2f} 度"


def daily_rates(history: list[Record]) -> tuple[list[float], list[float]]:
    """每天取一筆最接近中午的確認讀數，算出相鄰兩筆之間的每日用量，依平日 / 週末分開。

    一天裡有很多筆（每小時）時也先收成一天一筆，上限仍是「每天幾度」。
    間隔不到 12 小時或超過 3 天的不拿來當樣本。
    """
    by_day: dict = {}
    for r in history:
        if r.status != "ok" or r.number is None:
            continue
        t = _t(r)
        cur = by_day.get(t.date())
        if cur is None or abs(t.hour + t.minute / 60 - NOON) < abs(_t(cur).hour + _t(cur).minute / 60 - NOON):
            by_day[t.date()] = r
    picks = [by_day[d] for d in sorted(by_day)]
    weekday, weekend = [], []
    for a, b in zip(picks, picks[1:]):
        t0, t1 = _t(a), _t(b)
        hours = (t1 - t0).total_seconds() / 3600
        if hours < 12 or hours > 24 * 3:  # 太短或中間缺太多天的不算
            continue
        rate = max(0.0, (low(b) - low(a))) / (hours / 24)
        (weekend if _weekend_hours(t0, t1) >= hours / 2 else weekday).append(rate)
    return weekday, weekend


def _p90(xs: list[float]) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(0.9 * (len(xs) - 1))))]


def caps_from(history: list[Record], cs: CheckSettings) -> Caps:
    weekday, weekend = daily_rates(history)
    n = len(weekday) + len(weekend)
    if n < cs.warmup_days:
        return Caps(cs.loose_per_day, cs.loose_per_day, n, True)
    all_rates = weekday + weekend
    base = max(cs.floor_per_day, _p90(all_rates) * cs.factor)
    wd = max(cs.floor_per_day, _p90(weekday) * cs.factor) if len(weekday) >= 3 else base
    we = max(cs.floor_per_day, _p90(weekend) * cs.factor) if len(weekend) >= 3 else base
    return Caps(wd, max(we, wd), n, False)  # 週末的額度不低於平日


def allowed(t0: datetime, t1: datetime, caps: Caps, cs: CheckSettings) -> float:
    """t0 ~ t1 之間最多可能用幾度。

    滿 24 小時：平日、週末的小時各自乘上每日上限。
    不到 24 小時：照實際時數比例，但至少留 SHORT_SPIKE_M3（不超過當天的每日上限）
    給一次煮飯或洗澡。零增量、以及每小時 0.0x 度的正常增量都在這個範圍裡。
    """
    hours = max(0.0, (t1 - t0).total_seconds() / 3600)
    if hours <= 0:
        return caps.weekday + cs.slack
    we = _weekend_hours(t0, t1)
    wd = max(0.0, hours - we)
    proportional = (wd * caps.weekday + we * caps.weekend) / 24
    if hours < 24:
        rate = caps.weekend if we >= wd else caps.weekday
        proportional = max(proportional, min(rate, SHORT_SPIKE_M3))
    return proportional + cs.slack


@dataclass
class Verdict:
    status: str             # ok / pending / rejected
    reason: str = ""
    drop_decimals: bool = False  # 小數不合理，這次只記整數


def judge(new: Record, base: Record | None, caps: Caps, cs: CheckSettings, max_increase: int) -> Verdict:
    if base is None or base.number is None:
        return Verdict("ok")
    if new.reading is None:
        return Verdict("ok")
    diff_int = new.reading - (base.reading or 0)
    if diff_int > max_increase:
        return Verdict("rejected", f"比上次 {base.display} 多了 {diff_int} 度，超過上限 {max_increase}（一定是誤讀）")
    if diff_int < 0:
        return Verdict("pending", f"比上次 {base.display} 還小（瓦斯表只會增加）")

    drop = False
    if new.decimals and high(new) < low(base) - TOL:
        # 整數一樣、只有小數變小 → 這次的小數不採用
        drop = True
        new = Record(new.time, new.reading, new.status, value=float(new.reading), decimals="")

    min_inc = low(new) - high(base)
    limit = allowed(_t(base), _t(new), caps, cs)
    if min_inc > limit:
        hours = (_t(new) - _t(base)).total_seconds() / 3600
        span = f"{hours / 24:.1f} 天" if hours >= 24 else f"{hours:.1f} 小時"
        return Verdict("pending", f"{span}內增加了 {low(new) - low(base):.2f} 度，超過合理範圍 {limit:.2f} 度"
                                  f"（{caps.describe()}）", drop)
    note = "小數比上次小，這次的小數不採用" if drop else ""
    return Verdict("ok", note, drop)


def consistent(a: Record, b: Record, caps: Caps, cs: CheckSettings) -> bool:
    """b 接在 a 後面合不合理：沒有變少，增加量也在範圍內。"""
    if high(b) < low(a) - TOL:
        return False
    return low(b) - high(a) <= allowed(_t(a), _t(b), caps, cs)


@dataclass
class Resolution:
    confirm: list[Record]   # 改成 ok
    reject: list[Record]    # 改成 rejected（誤讀）
    reason_confirm: str = ""
    reason_reject: str = ""


def resolve(base: Record | None, pendings: list[Record], new: Record, caps: Caps, cs: CheckSettings) -> Resolution:
    """新讀數 new 已經判定好狀態後，看看之前待確認的讀數能不能證實或推翻。pendings 不含 new。"""
    res = Resolution([], [])
    if new.status == "ok":
        for p in pendings:
            between = (base is None or consistent(base, p, caps, cs)) and consistent(p, new, caps, cs)
            (res.confirm if between else res.reject).append(p)
        res.reason_confirm = f"後續讀數 {new.display}（{new.time[5:16].replace('T', ' ')}）證實"
        res.reason_reject = f"和前後讀數接不上，判定誤讀（後續讀數 {new.display}）"
        return res

    if new.status != "pending":
        return res
    chain = pendings[-2:] + [new]
    if len(chain) < 3:
        return res
    c0, c1, c2 = chain
    span = (_t(c2) - _t(c0)).total_seconds() / 3600
    if span < MIN_SPAN_HOURS or not (consistent(c0, c1, caps, cs) and consistent(c1, c2, caps, cs)):
        return res
    res.confirm = list(chain)
    res.reason_confirm = f"連續 3 筆讀數彼此接得上（跨 {span:.0f} 小時），自動證實"
    for p in pendings[:-2]:
        ok = (base is None or consistent(base, p, caps, cs)) and consistent(p, c0, caps, cs)
        (res.confirm if ok else res.reject).append(p)
    if base is not None and high(c0) < low(base) - TOL:
        res.reject.append(base)  # 原本的基準比後面 3 筆都大 → 基準才是誤讀
    res.reason_reject = "和後續連續 3 筆讀數接不上，判定誤讀"
    return res
