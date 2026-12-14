"""存成成功之前的第二道檢查：不能倒退，增加也不能快過設定的速度。

[check] 仍負責「待確認 / 誤讀」。這裡只擋「本來會存成 ok」的讀數：
整數變少，或度數比上一筆成功讀數少超過 drop_tolerance，或增加快過
max_rate_per_hour（再短也至少留 min_allowance）。這種讀數改存成 suspect，
不拿來算用量、不拿去自報、也不自動學模板。

config.toml 沒有 [sanity] 時用這裡的預設（NAS 的設定檔不會被 deploy 覆蓋）。
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import load_section

log = logging.getLogger("gas_bot")


@dataclass(frozen=True)
class SanitySettings:
    max_rate_per_hour: float = 2.0
    min_allowance: float = 0.5
    drop_tolerance: float = 0.05


def load_sanity(path: Path | None = None) -> SanitySettings:
    raw = load_section("sanity", path) if path else load_section("sanity")
    base = SanitySettings()

    def num(key: str, default: float) -> float:
        if key not in raw:
            return default
        return float(raw[key])

    return SanitySettings(
        max_rate_per_hour=num("max_rate_per_hour", base.max_rate_per_hour),
        min_allowance=num("min_allowance", base.min_allowance),
        drop_tolerance=num("drop_tolerance", base.drop_tolerance),
    )


def _value(rec) -> float | None:
    if rec is None:
        return None
    if getattr(rec, "value", None) is not None:
        return float(rec.value)
    if getattr(rec, "reading", None) is not None:
        return float(rec.reading)
    return None


def _integer(rec, value: float | None) -> int | None:
    if rec is not None and getattr(rec, "reading", None) is not None:
        return int(rec.reading)
    if value is None:
        return None
    return int(value)


def _hours(t0: str, t1: str) -> float:
    return (datetime.fromisoformat(t1) - datetime.fromisoformat(t0)).total_seconds() / 3600


def _decimals_unknown(rec) -> bool:
    if rec is None:
        return False
    fn = getattr(rec, "decimals_unknown", None)
    if callable(fn):
        return bool(fn())
    dec = getattr(rec, "decimals", "") or ""
    note = getattr(rec, "note", "") or ""
    return "?" in dec or "小數 ?" in note or "小數??" in note


def _shown(rec, value: float | None) -> str:
    display = getattr(rec, "display", "") or ""
    if display:
        return display
    if value is None:
        return ""
    return str(int(value)) if value == int(value) else f"{value:g}"


def reason_for(new, prior, settings: SanitySettings | None = None) -> str | None:
    """new 比上一筆成功讀數不合理時，回傳繁體中文原因；否則 None。

    任一邊小數沒讀全時只比整數：整數沒變少就不算倒退；增加量用整數差，
    並多給 1 度，涵蓋沒讀到的小數。兩邊都有小數時仍比實際度數。
    """
    settings = settings or load_sanity()
    if prior is None:
        return None
    new_v, prior_v = _value(new), _value(prior)
    new_i, prior_i = _integer(new, new_v), _integer(prior, prior_v)
    if new_i is None or prior_i is None:
        return None
    shown = _shown(prior, prior_v)
    elapsed = max(0.0, _hours(prior.time, new.time))
    allowance = max(settings.min_allowance, settings.max_rate_per_hour * elapsed)
    if _decimals_unknown(new) or _decimals_unknown(prior):
        if new_i < prior_i:
            return f"倒退：上一筆 {shown}"
        delta = float(new_i - prior_i)
        if delta > allowance + 1.0 + 1e-9:
            return f"增加過快：{elapsed:.1f} 小時整數增加 {delta:.0f} 度，上限 {allowance + 1:.2f}（含小數不明的 1 度）"
        return None
    if new_v is None or prior_v is None:
        return None
    if new_i < prior_i or new_v < prior_v - settings.drop_tolerance:
        return f"倒退：上一筆 {shown}"
    delta = new_v - prior_v
    if delta > allowance + 1e-9:
        return f"增加過快：{elapsed:.1f} 小時增加 {delta:.2f} 度，上限 {allowance:.2f}"
    return None


def guard(new, prior, settings: SanitySettings | None = None) -> str | None:
    """new.status 是 ok 且過不了檢查時，改成 suspect 並把原因接到備註。回傳原因或 None。"""
    if getattr(new, "status", None) != "ok":
        return None
    reason = reason_for(new, prior, settings)
    if not reason:
        return None
    new.status = "suspect"
    new.note = f"{new.note}；{reason}" if new.note else reason
    return reason


def find_anomalies(records: list, settings: SanitySettings | None = None) -> list[tuple]:
    """依時間走訪目前是 ok 的讀數。倒退或超速的回傳 (紀錄, 原因)，而且不拿來當下一筆的基準。"""
    settings = settings or load_sanity()
    last = None
    found = []
    for rec in records:
        if getattr(rec, "status", None) != "ok" or _value(rec) is None:
            continue
        reason = reason_for(rec, last, settings)
        if reason:
            found.append((rec, reason))
        else:
            last = rec
    return found


def alert_suspect(data_dir: Path, when: datetime, display: str, reason: str) -> None:
    """可疑讀數的 Discord 提醒，同一天最多一則（notices 的 suspect-日期）。"""
    from .storage import add_notice, notice_sent

    key = f"suspect-{when.date().isoformat()}"
    if notice_sent(data_dir, key):
        return
    content = (f"⚠️ **讀數可疑** {display} m³：{reason}。"
               f"沒有當成成功讀數，也不會拿去自報。請到儀表板確認或修正。今天不會再重複提醒。")
    webhook = ""
    try:
        from .weekly import load_weekly_settings, send_discord
        webhook = load_weekly_settings().webhook
    except Exception:  # noqa: BLE001 — 沒有週報設定就只記 log
        send_discord = None  # type: ignore[assignment]
    if not webhook:
        log.warning("%s（沒有 Discord，不發）", content)
        add_notice(data_dir, key, "sent", "沒有 Discord")
        return
    add_notice(data_dir, key, "sent", "")
    err = send_discord(webhook, content)
    if err:
        log.error("可疑讀數提醒發送失敗：%s", err)
