/* 主題：自動 / 日間 / 夜色。自動依林口日出日落（Asia/Taipei），不連外網。
   舊的 localStorage gas-theme=light|dark 仍有效；沒存過或存成 auto 就用自動。 */
(function (root) {
  const LAT = 25.08, LON = 121.38, ZENITH = 90.833, TZ_HOURS = 8;

  function dayOfYear(y, m, d) {
    const start = Date.UTC(y, 0, 0);
    return Math.round((Date.UTC(y, m - 1, d) - start) / 86400000);
  }

  function sunEventUtcMinutes(y, m, d, rising) {
    const n = dayOfYear(y, m, d);
    const lngHour = LON / 15;
    const t = n + ((rising ? 6 : 18) - lngHour) / 24;
    const M = 0.9856 * t - 3.289;
    let L = (M + 1.916 * Math.sin(M * Math.PI / 180) + 0.020 * Math.sin(2 * M * Math.PI / 180) + 282.634) % 360;
    if (L < 0) L += 360;
    let RA = Math.atan(0.91764 * Math.tan(L * Math.PI / 180)) * 180 / Math.PI;
    RA = (RA + 360) % 360;
    RA = (RA + (Math.floor(L / 90) * 90 - Math.floor(RA / 90) * 90)) / 15;
    const sinDec = 0.39782 * Math.sin(L * Math.PI / 180);
    const cosDec = Math.cos(Math.asin(sinDec));
    const cosH = (Math.cos(ZENITH * Math.PI / 180) - sinDec * Math.sin(LAT * Math.PI / 180))
      / (cosDec * Math.cos(LAT * Math.PI / 180));
    if (cosH > 1 || cosH < -1) return null;
    let H = rising ? (360 - Math.acos(cosH) * 180 / Math.PI) : (Math.acos(cosH) * 180 / Math.PI);
    H /= 15;
    const T = H + RA - 0.06571 * t - 6.622;
    let UT = (T - lngHour) % 24;
    if (UT < 0) UT += 24;
    return UT * 60;
  }

  function taipeiParts(when) {
    const t = new Date(when.getTime() + TZ_HOURS * 3600000);
    return { y: t.getUTCFullYear(), m: t.getUTCMonth() + 1, d: t.getUTCDate(),
             minutes: t.getUTCHours() * 60 + t.getUTCMinutes() + t.getUTCSeconds() / 60 };
  }

  function linkouSunTimes(when) {
    const p = taipeiParts(when || new Date());
    const rise = sunEventUtcMinutes(p.y, p.m, p.d, true);
    const sett = sunEventUtcMinutes(p.y, p.m, p.d, false);
    if (rise == null || sett == null) return null;
    const wrap = (mins) => ((mins % 1440) + 1440) % 1440;
    return { sunrise: wrap(rise + TZ_HOURS * 60), sunset: wrap(sett + TZ_HOURS * 60), now: p.minutes };
  }

  function isDaylight(when) {
    const t = linkouSunTimes(when);
    if (!t) return true;
    return t.now >= t.sunrise && t.now < t.sunset;
  }

  function readPref() {
    try {
      const saved = localStorage.getItem("gas-theme");
      if (saved === "light" || saved === "dark" || saved === "auto") return saved;
    } catch (e) { /* 測試環境可能沒有 localStorage */ }
    return "auto";
  }

  function resolvedTheme(pref, when) {
    if (pref === "light") return "light";
    if (pref === "dark") return "dark";
    return isDaylight(when) ? "light" : "dark";
  }

  function applyTheme(when) {
    const pref = readPref();
    document.documentElement.dataset.themePref = pref;
    document.documentElement.dataset.theme = resolvedTheme(pref, when);
    return pref;
  }

  const api = { linkouSunTimes, isDaylight, readPref, resolvedTheme, applyTheme, LAT, LON };
  root.GasTheme = api;
  if (typeof document !== "undefined") applyTheme();
})(typeof window !== "undefined" ? window : globalThis);
