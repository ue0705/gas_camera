"""林口日出日落（約 25.08N, 121.38E，Asia/Taipei）。

用 NOAA 近似公式，不連外網。儀表板「自動」主題用同一套算法在前端計算。
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

LINKOU_LAT = 25.08
LINKOU_LON = 121.38
TAIPEI = timezone(timedelta(hours=8))
ZENITH = 90.833  # 官方日出日落：太陽中心在地平線下 50 角分


def _day_of_year(day: date) -> int:
    return day.timetuple().tm_yday


def sun_event_minutes(day: date, *, rising: bool, lat: float = LINKOU_LAT,
                      lon: float = LINKOU_LON) -> float | None:
    """回傳當天日出或日落的 UTC 分鐘數（可含小數）。極晝／極夜回 None。"""
    n = _day_of_year(day)
    lng_hour = lon / 15.0
    t = n + ((6 - lng_hour) / 24.0 if rising else (18 - lng_hour) / 24.0)
    mean_anom = 0.9856 * t - 3.289
    true_long = (mean_anom + 1.916 * math.sin(math.radians(mean_anom))
                 + 0.020 * math.sin(math.radians(2 * mean_anom)) + 282.634) % 360
    ra = math.degrees(math.atan(0.91764 * math.tan(math.radians(true_long)))) % 360
    long_quad = math.floor(true_long / 90) * 90
    ra_quad = math.floor(ra / 90) * 90
    ra = (ra + (long_quad - ra_quad)) / 15.0
    sin_dec = 0.39782 * math.sin(math.radians(true_long))
    cos_dec = math.cos(math.asin(sin_dec))
    cos_h = ((math.cos(math.radians(ZENITH)) - sin_dec * math.sin(math.radians(lat)))
             / (cos_dec * math.cos(math.radians(lat))))
    if cos_h > 1 or cos_h < -1:
        return None
    h = (360 - math.degrees(math.acos(cos_h))) if rising else math.degrees(math.acos(cos_h))
    h /= 15.0
    local_t = h + ra - 0.06571 * t - 6.622
    utc_hours = (local_t - lng_hour) % 24
    return utc_hours * 60


def sun_times(day: date, *, lat: float = LINKOU_LAT, lon: float = LINKOU_LON,
              tz: timezone = TAIPEI) -> tuple[datetime, datetime] | None:
    """當天日出、日落（指定時區的 datetime）。"""
    rise = sun_event_minutes(day, rising=True, lat=lat, lon=lon)
    sett = sun_event_minutes(day, rising=False, lat=lat, lon=lon)
    if rise is None or sett is None:
        return None

    def as_local(utc_min: float) -> datetime:
        base = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        return (base + timedelta(minutes=utc_min)).astimezone(tz)

    sunrise = as_local(rise)
    sunset = as_local(sett)
    # UTC 分鐘換到台北後，日期應仍是當天；若跨日就加回一天。
    if sunrise.date() > day:
        sunrise -= timedelta(days=1)
    elif sunrise.date() < day:
        sunrise += timedelta(days=1)
    if sunset.date() > day:
        sunset -= timedelta(days=1)
    elif sunset.date() < day:
        sunset += timedelta(days=1)
    return sunrise, sunset


def is_daylight(when: datetime | None = None, *, lat: float = LINKOU_LAT,
                lon: float = LINKOU_LON) -> bool:
    """林口此刻是否已日出、尚未日落。"""
    when = when or datetime.now(TAIPEI)
    if when.tzinfo is None:
        when = when.replace(tzinfo=TAIPEI)
    else:
        when = when.astimezone(TAIPEI)
    times = sun_times(when.date(), lat=lat, lon=lon)
    if times is None:
        return True
    sunrise, sunset = times
    return sunrise <= when < sunset
