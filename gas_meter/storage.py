"""讀數紀錄存在 SQLite（data/gas.db）。第一次使用時會自動匯入舊的 readings.csv。"""

import csv
import sqlite3
import threading
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    time    TEXT    NOT NULL,             -- 本地時間 ISO 格式，例如 2026-12-11T12:00:05
    reading INTEGER,                      -- 整數度數（m³），失敗時為 NULL
    status  TEXT    NOT NULL,             -- ok / pending / suspect / misaligned / unknown_digit / rejected / capture_failed
    source  TEXT    NOT NULL DEFAULT '',  -- schedule（每日排程）/ line（LINE 查詢）/ cli（手動執行）
    note    TEXT    NOT NULL DEFAULT '',
    image   TEXT    NOT NULL DEFAULT ''   -- 失敗時保留的截圖路徑
);
CREATE INDEX IF NOT EXISTS idx_readings_time ON readings(time);

-- Bot 所在的群組 / 聊天室（被拉進群組、或群組裡有人說話時記下來；被踢出時標記 left_at）
CREATE TABLE IF NOT EXISTS chats (
    chat_id   TEXT PRIMARY KEY,
    kind      TEXT NOT NULL,            -- user（一對一）/ group / room
    joined_at TEXT NOT NULL,
    left_at   TEXT,
    name      TEXT NOT NULL DEFAULT ''  -- 群組名稱 / 好友的顯示名稱（向 LINE 查來的，儀表板顯示用）
);

-- 定期回報送出的紀錄。period 例如 2026-12，用來避免同一期重複報
CREATE TABLE IF NOT EXISTS reports (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    period  TEXT NOT NULL,
    time    TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    reading INTEGER,
    status  TEXT NOT NULL,              -- sent / failed
    note    TEXT NOT NULL DEFAULT ''
);

-- 其他通知（Discord 週報）送出的紀錄。key 例如 weekly-2026-12-14，用來避免同一週重複發
CREATE TABLE IF NOT EXISTS notices (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    key     TEXT NOT NULL,
    time    TEXT NOT NULL,
    status  TEXT NOT NULL,              -- sent / failed
    note    TEXT NOT NULL DEFAULT ''
);

-- 欣泰石油氣帳單歷史（每天中午查一次；同一期會 UPSERT 更新「已繳 / 未繳」）
CREATE TABLE IF NOT EXISTS htgas_bills (
    ym         TEXT PRIMARY KEY,   -- 收據年月份，例如 '202611'
    pointer    REAL NOT NULL,      -- 指針度數
    usage      REAL NOT NULL,      -- 計費度數
    amount     REAL NOT NULL,      -- 總金額
    status     TEXT NOT NULL,      -- 已繳 / 未繳 等
    updated_at TEXT NOT NULL       -- 本機最後更新時間 ISO
);

-- 欣泰同步狀態（單筆；每次 sync 結束 UPSERT 一次）
CREATE TABLE IF NOT EXISTS htgas_sync (
    id              INTEGER PRIMARY KEY CHECK(id = 1),
    last_try_at     TEXT NOT NULL DEFAULT '',   -- 最後一次嘗試的時間（成功或失敗）
    last_ok_at      TEXT NOT NULL DEFAULT '',   -- 最後一次成功的時間
    last_error      TEXT NOT NULL DEFAULT '',   -- 最後一次失敗的原因（成功時清空）
    captcha_tries   INTEGER NOT NULL DEFAULT 0  -- 最後一次成功花了幾次驗證碼
);

-- 瓦斯抄表網頁自動回報（雙月，見 gasline.py）。period 例如 2026-12，同一期成功只送一次
CREATE TABLE IF NOT EXISTS gasline_report (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    period        TEXT    NOT NULL,
    time          TEXT    NOT NULL,
    reading       INTEGER,
    ok            INTEGER NOT NULL,             -- 1 = 成功（含網站回已回報）
    outcome       TEXT    NOT NULL,             -- success / not_open / failed / dry_run / …
    message       TEXT    NOT NULL DEFAULT '',
    confirmation  TEXT    NOT NULL DEFAULT '',
    dry_run       INTEGER NOT NULL DEFAULT 0,
    auto          INTEGER                       -- 1 = 排程自動，0 = 手動；舊資料沒有這一欄
);
CREATE INDEX IF NOT EXISTS idx_gasline_report_period ON gasline_report(period);

-- 連續讀取（儀表板「連續讀 30 分鐘」，見 boost.py）。小計不存，每次從讀數算，改了讀數就跟著變
CREATE TABLE IF NOT EXISTS boosts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    planned     INTEGER NOT NULL,            -- 預計幾筆（進行中可以加）
    state       TEXT NOT NULL,               -- running / done / stopped / interrupted
    price       REAL                         -- 開始當下的每度單價
);
CREATE TABLE IF NOT EXISTS boost_shots (
    boost_id   INTEGER NOT NULL,
    seq        INTEGER NOT NULL,             -- 第幾筆，從 1 開始
    reading_id INTEGER NOT NULL,             -- readings.id
    raw        TEXT NOT NULL DEFAULT '',     -- 畫面讀到的度數（還沒套合理性檢查），例如 1537.5?
    PRIMARY KEY (boost_id, seq)
);
"""

# 後來加的欄位（舊資料庫會自動補上）
EXTRA_COLUMNS = {
    "value": "REAL",                       # 含小數的度數，例如 1533.46（小數讀不出來時就是整數）
    "decimals": "TEXT NOT NULL DEFAULT ''",  # 讀到的小數位數字，例如 '46'、'4'、''
    "cells": "TEXT NOT NULL DEFAULT ''",     # 小數格增強圖的檔名前綴（data/decimal_cells/），教數字用
    "digits_detail": "TEXT",                  # 每一位的數字與分數，JSON；舊資料是 NULL
    "orig_value": "REAL",                     # 第一次手動修正前的度數
    "orig_reading": "INTEGER",                # 第一次手動修正前的整數
    "edited_at": "TEXT",                      # 最後一次手動修正的時間
    "align_dx": "INTEGER",                    # 對齊位移（像素）；沒有參考圖時是 NULL
    "align_dy": "INTEGER",
    "align_score": "REAL",                    # 參考圖比對分數（數字輪盤不計）
    "align_scale": "REAL",                    # 參考塊的縮放；1 是跟當初一樣大
    "align_method": "TEXT",                   # homography / template；沒有對齊是 NULL
    "align_inliers": "INTEGER",               # 單應的內點數
}

_lock = threading.Lock()  # Bot、排程、儀表板在不同執行緒同時讀寫
_migrated: set[Path] = set()


@dataclass
class Record:
    time: str
    reading: int | None
    status: str
    note: str = ""
    image: str = ""
    source: str = ""
    value: float | None = None
    decimals: str = ""
    cells: str = ""
    id: int | None = None
    digits_detail: str = ""
    orig_value: float | None = None
    orig_reading: int | None = None
    edited_at: str = ""
    align_dx: int | None = None
    align_dy: int | None = None
    align_score: float | None = None
    align_scale: float | None = None
    align_method: str | None = None
    align_inliers: int | None = None

    @property
    def number(self) -> float | None:
        """含小數的度數；舊資料沒有 value 時用整數。"""
        if self.value is not None:
            return self.value
        return None if self.reading is None else float(self.reading)

    def decimals_unknown(self) -> bool:
        """小數沒讀全：欄位裡有 ?，或備註寫了「小數 ??」。這種讀數的 value 不該是 .0。

        手動修正過（`edited_at` 不空）之後只看目前的 `decimals`：備註裡留的「小數 ??」是辨識當下
        寫的、手動修正時刻意保留下來，不代表現在的狀態，否則「目前度數」和讀數紀錄的 `display`
        會永遠卡在 `1536.??`。
        """
        dec = self.decimals or ""
        if "?" in dec:
            return True
        if self.edited_at:
            return False
        note = self.note or ""
        return "小數 ?" in note or "小數??" in note

    @property
    def display(self) -> str:
        """顯示用：1533.46、1533.4、1533、1533.??（小數沒讀到）。"""
        if self.reading is None:
            return ""
        if self.decimals and "?" in self.decimals:
            return f"{self.reading}.{self.decimals}"
        if self.decimals_unknown():
            return f"{self.reading}.??"
        return f"{self.reading}.{self.decimals}" if self.decimals else str(self.reading)

    @property
    def resolution(self) -> float:
        """這筆讀數的精度：讀到兩位小數是 0.01；小數不明或只有整數是 1。"""
        if not self.decimals or self.decimals_unknown():
            return 1.0
        return 10.0 ** -len(self.decimals)


def db_path(data_dir: Path) -> Path:
    return data_dir / "gas.db"


def connect(data_dir: Path) -> sqlite3.Connection:
    data_dir.mkdir(parents=True, exist_ok=True)
    path = db_path(data_dir)
    con = sqlite3.connect(path, timeout=10)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    if path not in _migrated:
        _migrate(con)
        _migrated.add(path)
    _import_legacy_csv(con, data_dir)
    return con


def _migrate(con: sqlite3.Connection) -> None:
    have = {r["name"] for r in con.execute("PRAGMA table_info(readings)")}
    chat_cols = {r["name"] for r in con.execute("PRAGMA table_info(chats)")}
    with con:
        if "name" not in chat_cols:
            con.execute("ALTER TABLE chats ADD COLUMN name TEXT NOT NULL DEFAULT ''")
        for name, decl in EXTRA_COLUMNS.items():
            if name not in have:
                con.execute(f"ALTER TABLE readings ADD COLUMN {name} {decl}")
        gasline_cols = {r["name"] for r in con.execute("PRAGMA table_info(gasline_report)")}
        if gasline_cols and "auto" not in gasline_cols:
            con.execute("ALTER TABLE gasline_report ADD COLUMN auto INTEGER")
        # 小數讀成 ?? 時 value 要留 NULL，不能補成整數.0（否則會被當成比 1533.46 還小）
        con.execute("UPDATE readings SET value = reading WHERE value IS NULL AND reading IS NOT NULL "
                    "AND INSTR(COALESCE(decimals, ''), '?') = 0 "
                    "AND INSTR(COALESCE(note, ''), '小數 ?') = 0 "
                    "AND INSTR(COALESCE(note, ''), '小數??') = 0")


def _import_legacy_csv(con: sqlite3.Connection, data_dir: Path) -> None:
    """把舊版的 data/readings.csv 匯入一次，匯入後改名成 readings.csv.imported。"""
    csv_path = data_dir / "readings.csv"
    if not csv_path.exists():
        return
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        rows = [(r["time"], int(r["reading"]) if r["reading"] else None, r["status"], "cli",
                 r.get("note", ""), r.get("image", "")) for r in csv.DictReader(f)]
    with con:
        con.executemany("INSERT INTO readings (time, reading, status, source, note, image) "
                        "VALUES (?, ?, ?, ?, ?, ?)", rows)
    backup = csv_path.with_name(f"readings.{datetime.now():%Y%m%d_%H%M%S}.csv.imported")
    csv_path.rename(backup)


def append_record(data_dir: Path, rec: Record) -> int:
    # 小數不明時不要把 value 補成整數.0
    if rec.value is None and rec.reading is not None and not rec.decimals_unknown():
        rec.value = float(rec.reading)
    with _lock:
        con = connect(data_dir)
        with con:
            cur = con.execute("INSERT INTO readings (time, reading, status, source, note, image, value, decimals, cells, "
                              "digits_detail, orig_value, orig_reading, edited_at, align_dx, align_dy, align_score, "
                              "align_scale, align_method, align_inliers) "
                              "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                              (rec.time, rec.reading, rec.status, rec.source, rec.note, rec.image,
                               rec.value, rec.decimals, rec.cells, rec.digits_detail or None,
                               rec.orig_value, rec.orig_reading, rec.edited_at or None,
                               rec.align_dx, rec.align_dy, rec.align_score,
                               rec.align_scale, rec.align_method, rec.align_inliers))
        con.close()
    rec.id = cur.lastrowid
    return rec.id  # type: ignore[return-value]


def _to_record(row: sqlite3.Row | None) -> Record | None:
    if row is None:
        return None
    keys = row.keys()
    return Record(row["time"], row["reading"], row["status"], row["note"], row["image"], row["source"],
                  row["value"], row["decimals"] or "", row["cells"] or "", row["id"],
                  (row["digits_detail"] or "") if "digits_detail" in keys else "",
                  row["orig_value"] if "orig_value" in keys else None,
                  row["orig_reading"] if "orig_reading" in keys else None,
                  (row["edited_at"] or "") if "edited_at" in keys else "",
                  row["align_dx"] if "align_dx" in keys else None,
                  row["align_dy"] if "align_dy" in keys else None,
                  row["align_score"] if "align_score" in keys else None,
                  row["align_scale"] if "align_scale" in keys else None,
                  row["align_method"] if "align_method" in keys else None,
                  row["align_inliers"] if "align_inliers" in keys else None)


def get_record(data_dir: Path, rec_id: int) -> Record | None:
    with _lock:
        con = connect(data_dir)
        row = con.execute("SELECT * FROM readings WHERE id = ?", (rec_id,)).fetchone()
        con.close()
    return _to_record(row)


def set_status(data_dir: Path, rec_id: int, status: str, note: str | None = None) -> str:
    """改一筆紀錄的狀態（待確認 → 確認 / 誤讀）。note 會接在原本的備註後面。

    要改成 ok 時先做倒退／超速檢查；過不了就改存 suspect，並回傳實際寫入的狀態。
    """
    downgraded = None
    with _lock:
        con = connect(data_dir)
        row = con.execute("SELECT * FROM readings WHERE id = ?", (rec_id,)).fetchone()
        rec = _to_record(row)
        if rec is not None and status == "ok":
            from .sanity import alert_suspect, load_sanity, reason_for
            prior = _prior_ok_row(con, rec.time, rec_id)
            reason = reason_for(rec, prior, load_sanity())
            if reason:
                status = "suspect"
                note = reason if not note else f"{note}；{reason}"
                downgraded = (rec, reason)
        with con:
            if note:
                con.execute("UPDATE readings SET status = ?, note = trim(note || '；' || ?, '；') WHERE id = ?",
                            (status, note, rec_id))
            else:
                con.execute("UPDATE readings SET status = ? WHERE id = ?", (status, rec_id))
        con.close()
    if downgraded is not None:
        rec, reason = downgraded
        when = datetime.fromisoformat(rec.time)
        alert_suspect(data_dir, when, rec.display or str(rec.number or ""), reason)
    return status


def _prior_ok_row(con: sqlite3.Connection, before_time: str, exclude_id: int | None) -> Record | None:
    if exclude_id is None:
        row = con.execute("SELECT * FROM readings WHERE status = 'ok' AND time < ? "
                          "ORDER BY time DESC, id DESC LIMIT 1", (before_time,)).fetchone()
    else:
        row = con.execute("SELECT * FROM readings WHERE status = 'ok' AND time < ? AND id != ? "
                          "ORDER BY time DESC, id DESC LIMIT 1", (before_time, exclude_id)).fetchone()
    return _to_record(row)


def is_fabricated_unknown_decimal(rec: Record) -> bool:
    """小數沒讀到，但 value 被寫成整數.0。手動修正過的不算。"""
    if rec.edited_at or rec.reading is None or rec.value is None:
        return False
    if not rec.decimals_unknown():
        return False
    return abs(float(rec.value) - float(rec.reading)) < 1e-6


def clear_fabricated_unknown_decimals(data_dir: Path, apply: bool = False) -> list[Record]:
    """找出 value 被編成 .0 的「小數 ??」讀數。apply 時把 value 清成 NULL，並把小數欄標成 ??。"""
    import re
    found = [r for r in all_records(data_dir) if is_fabricated_unknown_decimal(r)]
    if not apply:
        return found
    pat = re.compile(r"小數\s*([0-9?]*)")
    with _lock:
        con = connect(data_dir)
        with con:
            for rec in found:
                if rec.id is None:
                    continue
                dec = rec.decimals or ""
                if "?" not in dec:
                    matched = pat.search(rec.note or "")
                    token = matched.group(1) if matched else ""
                    dec = token if "?" in token else "??"
                con.execute("UPDATE readings SET value = NULL, decimals = ? "
                            "WHERE id = ? AND (edited_at IS NULL OR edited_at = '')",
                            (dec, rec.id))
        con.close()
    return found


def prior_ok_before(data_dir: Path, before_time: str, exclude_id: int | None = None) -> Record | None:
    """某個時間之前最後一筆成功讀數。"""
    with _lock:
        con = connect(data_dir)
        rec = _prior_ok_row(con, before_time, exclude_id)
        con.close()
    return rec


def edit_record(data_dir: Path, rec_id: int, *, reading: int, decimals: str, status: str) -> Record | None:
    """手動修正度數與狀態。第一次修正把當時的度數記到 orig_value / orig_reading。"""
    value = float(reading) + (int(decimals) / 10 ** len(decimals) if decimals else 0.0)
    now = now_iso()
    with _lock:
        con = connect(data_dir)
        row = con.execute("SELECT * FROM readings WHERE id = ?", (rec_id,)).fetchone()
        rec = _to_record(row)
        if rec is None:
            con.close()
            return None
        first = not rec.edited_at
        if first:
            orig_value, orig_reading = rec.number, rec.reading
            shown = rec.display or ("" if rec.number is None else str(rec.number))
            extra = f"已手動修正（原 {shown}）" if shown else "已手動修正"
            note = f"{rec.note}；{extra}" if rec.note else extra
        else:
            orig_value, orig_reading, note = rec.orig_value, rec.orig_reading, rec.note
        with con:
            con.execute("UPDATE readings SET reading=?, value=?, decimals=?, status=?, note=?, "
                        "orig_value=?, orig_reading=?, edited_at=? WHERE id=?",
                        (reading, value, decimals, status, note, orig_value, orig_reading, now, rec_id))
        con.close()
    return get_record(data_dir, rec_id)


def delete_record(data_dir: Path, rec_id: int) -> Record | None:
    """刪掉一筆讀數。回傳刪掉之前的內容；找不到就 None。"""
    with _lock:
        con = connect(data_dir)
        row = con.execute("SELECT * FROM readings WHERE id = ?", (rec_id,)).fetchone()
        rec = _to_record(row)
        if rec is None:
            con.close()
            return None
        with con:
            con.execute("DELETE FROM readings WHERE id = ?", (rec_id,))
        con.close()
    return rec


def set_decimals(data_dir: Path, rec_id: int, decimals: str) -> None:
    """人工教過小數之後，用正確的小數更新那筆紀錄。"""
    with _lock:
        con = connect(data_dir)
        with con:
            con.execute("UPDATE readings SET decimals = ?, "
                        "value = reading + CASE WHEN ? = '' THEN 0 ELSE CAST(? AS REAL) / ? END WHERE id = ?",
                        (decimals, decimals, decimals or "0", 10 ** len(decimals), rec_id))
        con.close()


def records_after(data_dir: Path, after_time: str | None, statuses: tuple[str, ...]) -> list[Record]:
    """某個時間之後、狀態符合的紀錄（舊到新）。"""
    marks = ",".join("?" * len(statuses))
    with _lock:
        con = connect(data_dir)
        rows = con.execute(f"SELECT * FROM readings WHERE status IN ({marks}) AND time > ? ORDER BY time, id",
                           (*statuses, after_time or "")).fetchall()
        con.close()
    return [r for row in rows if (r := _to_record(row))]


def latest_with_cells(data_dir: Path, limit: int = 1) -> list[Record]:
    """最近有小數格圖的紀錄（新到舊），儀表板「教小數」用。"""
    with _lock:
        con = connect(data_dir)
        rows = con.execute("SELECT * FROM readings WHERE cells != '' ORDER BY time DESC, id DESC LIMIT ?",
                           (limit,)).fetchall()
        con.close()
    return [r for row in rows if (r := _to_record(row))]


def last_shot_time(data_dir: Path) -> str:
    """最近一次有拍到畫面的讀取時間（latest.jpg 就是那次的截圖）；沒有就回空字串。"""
    with _lock:
        con = connect(data_dir)
        row = con.execute("SELECT time FROM readings WHERE status != 'capture_failed' "
                          "ORDER BY time DESC, id DESC LIMIT 1").fetchone()
        con.close()
    return row["time"] if row else ""


def last_ok_record(data_dir: Path) -> Record | None:
    """最後一筆完整讀到的成功讀數。小數欄位含 `?`（1536.?0 之類）不算：圖表會倒退、hero 會顯示「?」。"""
    with _lock:
        con = connect(data_dir)
        row = con.execute("SELECT * FROM readings WHERE status = 'ok' "
                          "AND (decimals = '' OR instr(decimals, '?') = 0) "
                          "ORDER BY time DESC, id DESC LIMIT 1").fetchone()
        con.close()
    return _to_record(row)


def has_ok_reading_on(data_dir: Path, day: date, source: str) -> bool:
    """那天有沒有讀到度數（待確認的也算：截圖和辨識都成功了，只是數字還要再確認）。"""
    with _lock:
        con = connect(data_dir)
        row = con.execute("SELECT 1 FROM readings WHERE status IN ('ok', 'pending') AND source = ? "
                          "AND substr(time, 1, 10) = ? LIMIT 1", (source, day.isoformat())).fetchone()
        con.close()
    return row is not None


def _iso_sec(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


def latest_slot_reading(data_dir: Path, start: datetime, end: datetime, source: str) -> Record | None:
    """[start, end) 裡最新的一筆成功、待確認或可疑讀數。沒有就回 None。

    排程用這個判斷「這個時段已經讀過」。可疑讀數也算讀過（不再重試），但不是成功。
    """
    with _lock:
        con = connect(data_dir)
        row = con.execute("SELECT * FROM readings WHERE status IN ('ok', 'pending', 'suspect') AND source = ? "
                          "AND time >= ? AND time < ? ORDER BY time DESC, id DESC LIMIT 1",
                          (source, _iso_sec(start), _iso_sec(end))).fetchone()
        con.close()
    return _to_record(row)


def schedule_reading_times(data_dir: Path, since: datetime, until: datetime, source: str) -> list[datetime]:
    """[since, until) 裡成功或待確認讀數的時間，舊到新。算連續失敗幾個時段用。"""
    with _lock:
        con = connect(data_dir)
        rows = con.execute("SELECT time FROM readings WHERE status IN ('ok', 'pending', 'suspect') AND source = ? "
                           "AND time >= ? AND time < ? ORDER BY time",
                           (source, _iso_sec(since), _iso_sec(until))).fetchall()
        con.close()
    return [datetime.fromisoformat(r["time"]) for r in rows]


def all_records(data_dir: Path) -> list[Record]:
    with _lock:
        con = connect(data_dir)
        rows = con.execute("SELECT * FROM readings ORDER BY time, id").fetchall()
        con.close()
    return [r for row in rows if (r := _to_record(row))]


# ---------- 連續讀取 ----------
def add_boost(data_dir: Path, planned: int, price: float | None) -> int:
    with _lock:
        con = connect(data_dir)
        with con:
            cur = con.execute("INSERT INTO boosts (started_at, planned, state, price) VALUES (?, ?, 'running', ?)",
                              (now_iso(), planned, price))
        con.close()
    return cur.lastrowid  # type: ignore[return-value]


def finish_boost(data_dir: Path, boost_id: int, state: str) -> None:
    with _lock:
        con = connect(data_dir)
        with con:
            con.execute("UPDATE boosts SET state = ?, finished_at = ? WHERE id = ?", (state, now_iso(), boost_id))
        con.close()


def set_boost_planned(data_dir: Path, boost_id: int, planned: int) -> None:
    with _lock:
        con = connect(data_dir)
        with con:
            con.execute("UPDATE boosts SET planned = ? WHERE id = ?", (planned, boost_id))
        con.close()


def add_boost_shot(data_dir: Path, boost_id: int, seq: int, reading_id: int, raw: str) -> None:
    with _lock:
        con = connect(data_dir)
        with con:
            con.execute("INSERT INTO boost_shots (boost_id, seq, reading_id, raw) VALUES (?, ?, ?, ?)",
                        (boost_id, seq, reading_id, raw))
        con.close()


def list_boosts(data_dir: Path, limit: int = 20) -> list[dict]:
    """最近幾次連續讀取，新到舊。"""
    with _lock:
        con = connect(data_dir)
        rows = con.execute("SELECT * FROM boosts ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        con.close()
    return [dict(r) for r in rows]


def boost_running(data_dir: Path) -> bool:
    return any(b["state"] == "running" for b in list_boosts(data_dir, 1))


def boost_rows(data_dir: Path, boost_id: int) -> list[tuple[int, Record, str]]:
    """一次連續讀取的 (第幾筆, 讀數, 畫面讀到的度數)。被刪掉的讀數不會出現。"""
    with _lock:
        con = connect(data_dir)
        rows = con.execute("SELECT r.*, s.seq, s.raw FROM boost_shots s JOIN readings r ON r.id = s.reading_id "
                           "WHERE s.boost_id = ? ORDER BY s.seq", (boost_id,)).fetchall()
        con.close()
    return [(row["seq"], rec, row["raw"]) for row in rows if (rec := _to_record(row))]


def settle_record(data_dir: Path, rec_id: int, status: str, value: float | None, note: str) -> None:
    """連續讀取收尾時改一筆的狀態；有給 value（兩位小數）就一起改度數。手動修正過的不動。"""
    with _lock:
        con = connect(data_dir)
        with con:
            if value is not None:
                # 備註裡辨識當下寫的「小數 5?」會讓 decimals_unknown() 一直當成沒讀全，換個說法留著
                row = con.execute("SELECT note FROM readings WHERE id = ?", (rec_id,)).fetchone()
                old = (row["note"] if row else "").replace("小數 ?", "小數原讀 ?").replace("小數??", "小數原讀 ??")
                shown = f"{value:.2f}"
                con.execute("UPDATE readings SET reading = ?, value = ?, decimals = ?, note = ? "
                            "WHERE id = ? AND COALESCE(edited_at, '') = ''",
                            (int(shown[:-3]), float(shown), shown[-2:], old, rec_id))
            con.execute("UPDATE readings SET status = ?, note = trim(note || '；' || ?, '；') "
                        "WHERE id = ? AND COALESCE(edited_at, '') = ''", (status, note, rec_id))
        con.close()


# ---------- 群組 ----------
def remember_chat(data_dir: Path, chat_id: str, kind: str) -> bool:
    """記住 Bot 所在的群組；是新群組（或重新加入）時回傳 True。"""
    with _lock:
        con = connect(data_dir)
        try:
            row = con.execute("SELECT left_at FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
            if row is not None and row["left_at"] is None:
                return False  # 已經記住了（重啟後第一次收到這個聊天的訊息會走到這裡）
            with con:
                con.execute("INSERT INTO chats (chat_id, kind, joined_at, left_at) VALUES (?, ?, ?, NULL) "
                            "ON CONFLICT(chat_id) DO UPDATE SET joined_at = excluded.joined_at, left_at = NULL",
                            (chat_id, kind, now_iso()))
        finally:
            con.close()
    return True


def forget_chat(data_dir: Path, chat_id: str) -> None:
    with _lock:
        con = connect(data_dir)
        with con:
            con.execute("UPDATE chats SET left_at = ? WHERE chat_id = ?", (now_iso(), chat_id))
        con.close()


def set_chat_name(data_dir: Path, chat_id: str, name: str) -> None:
    with _lock:
        con = connect(data_dir)
        with con:
            con.execute("UPDATE chats SET name = ? WHERE chat_id = ?", (name, chat_id))
        con.close()


def known_chats(data_dir: Path) -> list[dict]:
    """Bot 目前所在的聊天：[{chat_id, kind, name, joined_at}]（不含已離開 / 封鎖的）。"""
    with _lock:
        con = connect(data_dir)
        rows = con.execute("SELECT chat_id, kind, name, joined_at FROM chats WHERE left_at IS NULL "
                           "ORDER BY joined_at").fetchall()
        con.close()
    return [dict(r) for r in rows]


def active_chats(data_dir: Path) -> list[str]:
    return list(active_chat_kinds(data_dir))


def active_chat_kinds(data_dir: Path) -> dict[str, str]:
    """{chat_id: kind}，kind 是 user / group / room。"""
    with _lock:
        con = connect(data_dir)
        rows = con.execute("SELECT chat_id, kind FROM chats WHERE left_at IS NULL ORDER BY joined_at").fetchall()
        con.close()
    return {r["chat_id"]: r["kind"] for r in rows}


# ---------- 定期回報 ----------
def add_report(data_dir: Path, period: str, chat_id: str, reading: int | None, status: str,
               note: str = "") -> None:
    with _lock:
        con = connect(data_dir)
        with con:
            con.execute("INSERT INTO reports (period, time, chat_id, reading, status, note) "
                        "VALUES (?, ?, ?, ?, ?, ?)", (period, now_iso(), chat_id, reading, status, note))
        con.close()


def report_sent(data_dir: Path, period: str) -> bool:
    with _lock:
        con = connect(data_dir)
        row = con.execute("SELECT 1 FROM reports WHERE period = ? AND status = 'sent' LIMIT 1",
                          (period,)).fetchone()
        con.close()
    return row is not None


def last_sent_report(data_dir: Path, before_period: str) -> tuple[str, int] | None:
    """上一期成功送出、而且有度數的回報：(時間, 度數)。"""
    with _lock:
        con = connect(data_dir)
        row = con.execute("SELECT time, reading FROM reports WHERE status = 'sent' AND reading IS NOT NULL "
                          "AND period < ? ORDER BY time DESC LIMIT 1", (before_period,)).fetchone()
        con.close()
    return (row["time"], row["reading"]) if row else None


def last_report(data_dir: Path) -> dict | None:
    with _lock:
        con = connect(data_dir)
        row = con.execute("SELECT period, time, reading, status FROM reports WHERE status = 'sent' "
                          "ORDER BY time DESC, id DESC LIMIT 1").fetchone()
        con.close()
    return dict(row) if row else None


# ---------- 其他通知（Discord 週報） ----------
def add_notice(data_dir: Path, key: str, status: str, note: str = "") -> None:
    with _lock:
        con = connect(data_dir)
        with con:
            con.execute("INSERT INTO notices (key, time, status, note) VALUES (?, ?, ?, ?)",
                        (key, now_iso(), status, note))
        con.close()


def notice_sent(data_dir: Path, key: str) -> bool:
    with _lock:
        con = connect(data_dir)
        row = con.execute("SELECT 1 FROM notices WHERE key = ? AND status = 'sent' LIMIT 1", (key,)).fetchone()
        con.close()
    return row is not None


# ---------- 欣泰石油氣帳單 ----------
def upsert_htgas_bills(data_dir: Path, bills: list) -> tuple[int, int]:
    """寫入或更新 htgas_bills。回傳 (新增幾筆, 更新幾筆)。
    bills 是 htgas.Bill 的清單（避免循環 import，這裡用 duck typing）。"""
    added = updated = 0
    now = now_iso()
    with _lock:
        con = connect(data_dir)
        with con:
            for b in bills:
                cur = con.execute("SELECT pointer, usage, amount, status FROM htgas_bills WHERE ym = ?", (b.ym,))
                row = cur.fetchone()
                if row is None:
                    con.execute("INSERT INTO htgas_bills (ym, pointer, usage, amount, status, updated_at) "
                                "VALUES (?, ?, ?, ?, ?, ?)",
                                (b.ym, b.pointer, b.usage, b.amount, b.status, now))
                    added += 1
                elif (row["pointer"], row["usage"], row["amount"], row["status"]) != (b.pointer, b.usage, b.amount, b.status):
                    con.execute("UPDATE htgas_bills SET pointer=?, usage=?, amount=?, status=?, updated_at=? WHERE ym=?",
                                (b.pointer, b.usage, b.amount, b.status, now, b.ym))
                    updated += 1
        con.close()
    return added, updated


def all_htgas_bills(data_dir: Path) -> list[dict]:
    """全部帳單歷史，最新的在前。"""
    with _lock:
        con = connect(data_dir)
        rows = con.execute("SELECT ym, pointer, usage, amount, status, updated_at "
                           "FROM htgas_bills ORDER BY ym DESC").fetchall()
        con.close()
    return [dict(r) for r in rows]


def record_htgas_sync(data_dir: Path, ok: bool, error: str = "", captcha_tries: int = 0) -> None:
    """記錄一次同步嘗試。成功時清空 last_error 並更新 last_ok_at。"""
    now = now_iso()
    with _lock:
        con = connect(data_dir)
        with con:
            row = con.execute("SELECT last_ok_at FROM htgas_sync WHERE id = 1").fetchone()
            last_ok = now if ok else (row["last_ok_at"] if row else "")
            err = "" if ok else error
            if row is None:
                con.execute("INSERT INTO htgas_sync (id, last_try_at, last_ok_at, last_error, captcha_tries) "
                            "VALUES (1, ?, ?, ?, ?)", (now, last_ok, err, captcha_tries))
            else:
                con.execute("UPDATE htgas_sync SET last_try_at=?, last_ok_at=?, last_error=?, captcha_tries=? "
                            "WHERE id=1", (now, last_ok, err, captcha_tries))
        con.close()


def htgas_sync_status(data_dir: Path) -> dict:
    """同步狀態；給儀表板用。沒跑過時各欄位都是空字串。"""
    with _lock:
        con = connect(data_dir)
        row = con.execute("SELECT last_try_at, last_ok_at, last_error, captcha_tries "
                          "FROM htgas_sync WHERE id = 1").fetchone()
        con.close()
    if row is None:
        return {"last_try_at": "", "last_ok_at": "", "last_error": "", "captcha_tries": 0}
    return dict(row)


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------- 瓦斯抄表網頁回報 ----------
def record_gasline_report(data_dir: Path, period: str, reading: int | None, ok: bool,
                          outcome: str, message: str = "", confirmation: str = "",
                          dry_run: bool = False, auto: bool | None = None) -> None:
    with _lock:
        con = connect(data_dir)
        with con:
            con.execute(
                "INSERT INTO gasline_report (period, time, reading, ok, outcome, message, confirmation, dry_run, auto) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (period, now_iso(), reading, 1 if ok else 0, outcome, message, confirmation,
                 1 if dry_run else 0, None if auto is None else (1 if auto else 0)),
            )
        con.close()


def gasline_report_done(data_dir: Path, period: str) -> bool:
    """這一期已經成功送過（試跑不算）。"""
    if not period:
        return False
    with _lock:
        con = connect(data_dir)
        row = con.execute(
            "SELECT 1 FROM gasline_report WHERE period = ? AND ok = 1 AND dry_run = 0 LIMIT 1",
            (period,),
        ).fetchone()
        con.close()
    return row is not None


def last_gasline_report(data_dir: Path) -> dict | None:
    with _lock:
        con = connect(data_dir)
        row = con.execute(
            "SELECT period, time, reading, ok, outcome, message, confirmation, dry_run, auto "
            "FROM gasline_report ORDER BY id DESC LIMIT 1"
        ).fetchone()
        con.close()
    return dict(row) if row else None


def last_gasline_real_report(data_dir: Path) -> dict | None:
    """最近一次真的送出（試跑不算）。"""
    with _lock:
        con = connect(data_dir)
        row = con.execute(
            "SELECT period, time, reading, ok, outcome, message, confirmation, dry_run, auto "
            "FROM gasline_report WHERE dry_run = 0 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        con.close()
    return dict(row) if row else None


def gasline_attempts_on(data_dir: Path, day: date, *, include_dry_run: bool = False) -> int:
    """那天實際送出（或嘗試送出）幾次。試跑預設不算。"""
    with _lock:
        con = connect(data_dir)
        if include_dry_run:
            row = con.execute(
                "SELECT COUNT(*) AS n FROM gasline_report WHERE substr(time, 1, 10) = ?",
                (day.isoformat(),),
            ).fetchone()
        else:
            row = con.execute(
                "SELECT COUNT(*) AS n FROM gasline_report WHERE substr(time, 1, 10) = ? AND dry_run = 0",
                (day.isoformat(),),
            ).fetchone()
        con.close()
    return int(row["n"] if row else 0)


def last_gasline_ok_at(data_dir: Path) -> str:
    """最近一次成功送出的時間（試跑不算）。沒有就回空字串。"""
    with _lock:
        con = connect(data_dir)
        row = con.execute(
            "SELECT time FROM gasline_report WHERE ok = 1 AND dry_run = 0 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        con.close()
    return row["time"] if row else ""


def last_gasline_attempt_at(data_dir: Path) -> str:
    with _lock:
        con = connect(data_dir)
        row = con.execute(
            "SELECT time FROM gasline_report WHERE dry_run = 0 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        con.close()
    return row["time"] if row else ""
