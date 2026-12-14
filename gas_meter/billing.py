"""瓦斯費估算（設定在 config.toml 的 [billing]）。

欣泰石油氣的計費方式（https://www.htgas.com.tw/gas_fee.aspx?p=7）：
    每期氣費 = 基本費 + 使用度數 × 每度單價        （兩個月一期）
    計費期間內有調價時，單價用「各單價 × 天數」加權平均。
這裡只有一個「目前單價」，所以是估算；跨調價的那一期會和帳單差一點。

計費期間：抄表日就是自報度數日（[htgas.submit]，預設雙月 20 日），本期 = 上一個抄表日 ~ 下一個抄表日。
"""

from dataclasses import dataclass
from datetime import date, timedelta

from .config import load_section


@dataclass
class Billing:
    company: str
    price: float               # 元/m³
    price_since: str
    basic_fee_per_month: float
    months_per_bill: int
    links: list[dict]

    @property
    def basic_fee_per_bill(self) -> float:
        return self.basic_fee_per_month * self.months_per_bill

    def cost(self, used: float) -> float:
        """從量費（不含基本費）。"""
        return round(used * self.price, 0)


LINK_LABELS = [
    ("price_url", "最新氣價（欣泰官網）"),
    ("method_url", "氣費計費方式"),
    ("basic_fee_url", "基本費標準"),
    ("gov_url", "能源署 天然氣售價表"),
]


def load_billing() -> Billing | None:
    s = load_section("billing")
    if not s or not s.get("enabled", True):
        return None
    return Billing(
        company=str(s.get("company", "")),
        price=float(s.get("price_per_m3", 0)),
        price_since=str(s.get("price_since", "")),
        basic_fee_per_month=float(s.get("basic_fee_per_month", 0)),
        months_per_bill=int(s.get("months_per_bill", 2)),
        links=[{"label": label, "url": str(s[key])} for key, label in LINK_LABELS if s.get(key)],
    )


def period_bounds(today: date) -> tuple[date, date]:
    """本期的計費期間（上一個抄表日, 下一個抄表日）。抄表日用 [htgas.submit] 的月份和日期。"""
    from .htgas import is_submit_day, load_submit_day_settings

    s = load_submit_day_settings()
    start = next((today - timedelta(days=i) for i in range(1, 800) if is_submit_day(today - timedelta(days=i), s)),
                 today - timedelta(days=61))
    end = next((today + timedelta(days=i) for i in range(0, 800) if is_submit_day(today + timedelta(days=i), s)),
               start + timedelta(days=61))
    return start, end


def period_estimate(points: list, latest_number: float | None, latest_time: str | None,
                    b: Billing, today: date) -> dict | None:
    """本期到目前的用量與氣費，以及照目前速度估到期末。

    points 是每天一筆的確認讀數（當天最後一筆）。用量用天數估算，不會因為一天有很多筆而被放大。
    """
    if latest_number is None or not points:
        return None
    start, end = period_bounds(today)
    before = [p for p in points if p.day <= start]
    base = before[-1] if before else next((p for p in points if p.day > start), None)
    if base is None:
        return None
    partial = not before  # 系統開始記錄時已經過了抄表日：從第一筆讀數起算
    used = max(0.0, round(latest_number - base.reading, 2))
    from datetime import datetime
    latest_day = datetime.fromisoformat(latest_time).date() if latest_time else today
    elapsed = max(0, (latest_day - base.day).days)
    total = (end - start).days
    out = {
        "start": start.isoformat(), "end": end.isoformat(), "base_day": base.day.isoformat(),
        "base_reading": base.reading, "base_source": base.source, "partial": partial, "used": used,
        "days_elapsed": elapsed, "days_total": total,
        "usage_cost": b.cost(used), "cost_so_far": round(b.basic_fee_per_bill + b.cost(used)),
        "projected_used": None, "projected_cost": None,
    }
    if elapsed >= 3:  # 太短的資料推估不準
        per_day = used / elapsed
        remaining = max(0, (end - latest_day).days)
        proj = round(used + per_day * remaining, 1)
        if partial:  # 從第一筆讀數才開始記錄，期初到第一筆之間的用量用同樣速度補上
            proj = round(proj + per_day * max(0, (base.day - start).days), 1)
        out["projected_used"] = proj
        out["projected_cost"] = round(b.basic_fee_per_bill + b.cost(proj))
    return out


def billing_payload(points: list, latest_number: float | None, latest_time: str | None, today: date) -> dict:
    b = load_billing()
    if b is None:
        return {"enabled": False}
    return {
        "enabled": True, "company": b.company, "price": b.price, "price_since": b.price_since,
        "basic_fee_per_month": b.basic_fee_per_month, "months_per_bill": b.months_per_bill,
        "basic_fee_per_bill": b.basic_fee_per_bill, "links": b.links,
        "period": period_estimate(points, latest_number, latest_time, b, today),
    }
