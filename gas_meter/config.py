"""讀取 config.toml 與 .env。"""

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parent.parent
# Docker 裡把設定檔放在掛載的資料夾（例如 /app/config/config.toml），用環境變數 GAS_CONFIG 指定
CONFIG_PATH = Path(os.environ.get("GAS_CONFIG", PROJECT_DIR / "config.toml"))


@dataclass(frozen=True)
class DigitLayout:
    centers_x: tuple[int, ...]
    top: int
    bottom: int
    half_width: int
    search_margin: int

    def cell_box(self, i: int, pad: int = 0) -> tuple[int, int, int, int]:
        """第 i 位數字的格子 (x0, y0, x1, y1)，pad 是往外擴的像素。"""
        cx = self.centers_x[i]
        return (cx - self.half_width - pad, self.top - pad,
                cx + self.half_width + 1 + pad, self.bottom + 1 + pad)


@dataclass(frozen=True)
class DecimalLayout:
    """小數格的位置（1280x720 座標）與比對門檻。"""
    read_digits: int
    centers_x: tuple[int, ...]
    top: int
    bottom: int
    half_width: int
    search_margin: int
    min_score: float
    min_margin: float
    relaxed_min_score: float = 0.85
    relaxed_min_margin: float = 0.20


@dataclass(frozen=True)
class CheckSettings:
    warmup_days: int = 14
    loose_per_day: float = 5.0
    factor: float = 2.5
    floor_per_day: float = 0.5
    slack: float = 0.3


@dataclass(frozen=True)
class OcrSettings:
    """[ocr] 本地 Tesseract 交叉檢查。沒有這個區段時用這裡的預設（整數開、小數關）。"""
    enabled: bool = True
    decimals: bool = False          # 暗紅小數輪盤實測認不穩，預設不拿 OCR 改小數
    min_confidence: float = 70.0    # 單字信心（0–100）。到了才算讀到這一位，可以補模板的 ?
    veto_confidence: float = 90.0   # 四位都要到這個才可否決模板。沒到只寫備註，讀數照舊
    scale: int = 4                  # 放大倍數；格子太小時會再往上加，最多 8


@dataclass(frozen=True)
class LearnSettings:
    """[learn] 自動學新數字（見 learn.py）。"""
    enabled: bool = True
    interval_hours: float = 2.0       # 還有數字沒學會時，每隔幾小時多讀一次（0 = 不多讀）
    max_gap_hours: float = 3.0        # 有好幾個可能時，距離上次確認讀數幾小時內才取最接近的
    min_score: float = 0.88           # 已有樣本的數字：分數至少這麼多才算「是它」（白天畫面對夜視樣本約 0.92；還要落在可能的度數範圍內才採用）
    untaught_max_score: float = 0.75  # 還沒樣本的數字：那一格和所有已知數字都要低於這個分數


@dataclass(frozen=True)
class Config:
    rtsp_url: str
    stream: str
    fallback_stream: str
    timeout_sec: int
    retries: int
    frames: int
    warmup_frames: int
    layout: DigitLayout
    decimal: DecimalLayout | None
    check: CheckSettings
    learn: LearnSettings
    ocr: OcrSettings
    min_score: float
    min_margin: float
    relaxed_min_score: float
    relaxed_min_margin: float
    max_increase: int
    data_dir: Path
    templates_dir: Path


def load_section(name: str, path: Path = CONFIG_PATH) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f).get(name, {})


def _project_path(p: str) -> Path:
    path = Path(p)
    return path if path.is_absolute() else PROJECT_DIR / path


def _coerce(sample, value):
    if isinstance(sample, bool):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)
    return type(sample)(value)


def _ocr_settings(d: dict | None) -> OcrSettings:
    """沒有 [ocr]、或只寫了其中幾個鍵，其餘用預設。NAS 舊設定檔不必先合併。"""
    base = OcrSettings()
    if not d:
        return base
    kwargs = {}
    for key in OcrSettings.__dataclass_fields__:
        if key not in d:
            continue
        kwargs[key] = _coerce(getattr(base, key), d[key])
    return OcrSettings(**{**{k: getattr(base, k) for k in OcrSettings.__dataclass_fields__}, **kwargs})


def _decimal_layout(d: dict) -> DecimalLayout | None:
    if not d or not d.get("enabled", True) or int(d.get("read_digits", 0)) <= 0:
        return None
    centers = tuple(int(x) for x in d["centers_x"])
    return DecimalLayout(
        read_digits=min(int(d["read_digits"]), len(centers)),
        centers_x=centers, top=int(d["top"]), bottom=int(d["bottom"]),
        half_width=int(d["half_width"]), search_margin=int(d.get("search_margin", 3)),
        min_score=float(d.get("min_score", 0.85)), min_margin=float(d.get("min_margin", 0.05)),
        relaxed_min_score=float(d.get("relaxed_min_score", 0.85)),
        relaxed_min_margin=float(d.get("relaxed_min_margin", 0.20)),
    )


def load_config(path: Path = CONFIG_PATH, need_camera: bool = True) -> Config:
    load_dotenv(PROJECT_DIR / ".env")
    rtsp_url = os.environ.get("RTSP_URL", "").strip()
    if need_camera and not rtsp_url:
        raise SystemExit("找不到 RTSP_URL，請在 .env 設定（格式見 .env.example）")

    with open(path, "rb") as f:
        raw = tomllib.load(f)
    m = raw["meter"]

    return Config(
        rtsp_url=rtsp_url,
        stream=raw["camera"]["stream"],
        fallback_stream=str(raw["camera"].get("fallback_stream", "")).strip(),
        timeout_sec=int(raw["camera"]["timeout_sec"]),
        retries=int(raw["camera"]["retries"]),
        frames=max(1, int(raw["camera"].get("frames", 1))),
        warmup_frames=max(0, int(raw["camera"].get("warmup_frames", 9))),
        decimal=_decimal_layout(raw.get("decimal", {})),
        check=CheckSettings(**{k: type(getattr(CheckSettings, k))(v) for k, v in raw.get("check", {}).items()
                               if k in CheckSettings.__dataclass_fields__}),
        learn=LearnSettings(**{k: type(getattr(LearnSettings, k))(v) for k, v in raw.get("learn", {}).items()
                               if k in LearnSettings.__dataclass_fields__}),
        ocr=_ocr_settings(raw.get("ocr")),
        layout=DigitLayout(
            centers_x=tuple(int(x) for x in m["digit_centers_x"]),
            top=int(m["digit_top"]),
            bottom=int(m["digit_bottom"]),
            half_width=int(m["digit_half_width"]),
            search_margin=int(m["search_margin"]),
        ),
        min_score=float(m["min_score"]),
        min_margin=float(m["min_margin"]),
        relaxed_min_score=float(m.get("relaxed_min_score", 0.85)),
        relaxed_min_margin=float(m.get("relaxed_min_margin", 0.20)),
        max_increase=int(m["max_increase"]),
        data_dir=_project_path(raw["storage"]["data_dir"]),
        templates_dir=_project_path(raw["storage"]["templates_dir"]),
    )


# ---------- 從儀表板修改設定 ----------
def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, str):
        if "\n" in v:
            body = v.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
            return '"""\n' + body + '"""'
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    raise TypeError(f"不支援的設定值：{v!r}")


def update_config(changes: dict[str, dict], path: Path = CONFIG_PATH) -> None:
    """只改指定的值，保留檔案裡其他內容和註解。寫入前先確認結果能正確解析。"""
    import re

    text = path.read_text(encoding="utf-8")
    for section, values in changes.items():
        head = re.search(rf"^\[{re.escape(section)}\][ \t]*$", text, re.M)
        if not head:
            raise ValueError(f"config.toml 找不到 [{section}]")
        nxt = re.search(r"^\[[^\]]+\][ \t]*$", text[head.end():], re.M)
        start, end = head.end(), head.end() + (nxt.start() if nxt else len(text) - head.end())
        body = text[start:end]
        for key, value in values.items():
            new = f"{key} = {_toml_value(value)}"
            multi = re.search(rf'^{re.escape(key)}[ \t]*=[ \t]*"""(?:.|\n)*?"""', body, re.M)
            if multi:
                body = body[:multi.start()] + new + body[multi.end():]
                continue
            # 單行：保留行尾註解（例如 day = 24   # 幾號）
            line = re.search(rf'^{re.escape(key)}[ \t]*=[ \t]*(\[[^\]\n]*\]|"(?:[^"\\\n]|\\.)*"|[^#\n]*?)([ \t]*#[^\n]*)?$',
                             body, re.M)
            if line:
                body = body[:line.start()] + new + (line.group(2) or "") + body[line.end():]
            else:
                body = body.rstrip("\n") + "\n" + new + "\n\n"
        text = text[:start] + body + text[end:]

    parsed = tomllib.loads(text)
    for section, values in changes.items():
        for key, value in values.items():
            if parsed.get(section, {}).get(key) != value:
                raise ValueError(f"寫入 [{section}] {key} 後檢查不一致，沒有存檔")
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text(text, encoding="utf-8")
    path.with_suffix(".toml.bak").write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    tmp.replace(path)
