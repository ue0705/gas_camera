"""用 ffmpeg 從 RTSP 串流截一張圖。"""

import logging
import re
import subprocess
import time
from pathlib import Path

log = logging.getLogger("gas_bot")


def _say(msg: str) -> None:
    """Bot 執行時寫進執行紀錄；單獨跑指令時直接印出來。"""
    if logging.getLogger().handlers:
        log.info(msg)
    else:
        print(msg)


class CaptureError(RuntimeError):
    pass


def mask_credentials(text: str) -> str:
    """把 rtsp://帳號:密碼@ 換成 ***，避免密碼出現在 log。"""
    return re.sub(r"//[^@/\s]*@", "//***:***@", text)


def with_stream(url: str, stream: str) -> str:
    """把網址結尾的 /streamN 換成設定的串流。"""
    if re.search(r"/stream\d+$", url):
        return re.sub(r"/stream\d+$", f"/{stream}", url)
    return url.rstrip("/") + f"/{stream}"


FRAME_W, FRAME_H = 1280, 720  # 整數格子的位置是用 1280x720 量的，不管哪個串流都縮放成這個大小


def full_path(out_path: Path) -> Path:
    """原始解析度的截圖（小數比較小，要從這張切）：latest.jpg → latest_full.jpg。"""
    return out_path.with_name(out_path.stem + "_full" + out_path.suffix)


def _ffmpeg_frames(url: str, folder: Path, frames: int, timeout_sec: int) -> tuple[bool, str]:
    """抓 frames 張原始解析度的畫面到 folder/f01.jpg…"""
    for f in folder.glob("f*.jpg"):
        f.unlink()
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-rtsp_transport", "tcp",
        "-timeout", str(timeout_sec * 1_000_000),  # 連線逾時（微秒）
        "-i", url,
        "-frames:v", str(frames), "-q:v", "1", "-y", str(folder / "f%02d.jpg"),
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec + 5)
    except subprocess.TimeoutExpired:
        return False, f"超過 {timeout_sec + 5} 秒沒有完成"
    except FileNotFoundError:
        raise CaptureError("找不到 ffmpeg，請先執行：brew install ffmpeg") from None
    ok = r.returncode == 0 and any(folder.glob("f*.jpg"))
    return ok, mask_credentials(r.stderr.strip())[-300:] or ("" if ok else "沒有產生圖片")


def _compose(folder: Path, out_path: Path) -> int:
    """多張畫面取中位數（去掉壓縮雜訊），存原始解析度和 1280x720 各一張。回傳用了幾張。"""
    import cv2
    import numpy as np

    imgs = [im for f in sorted(folder.glob("f*.jpg")) if (im := cv2.imread(str(f))) is not None]
    imgs = [im for im in imgs if im.shape == imgs[0].shape]
    merged = imgs[0] if len(imgs) == 1 else np.median(np.stack(imgs), axis=0).astype(np.uint8)
    tmp_full, tmp = full_path(out_path).with_suffix(".partial.jpg"), out_path.with_suffix(".partial.jpg")
    cv2.imwrite(str(tmp_full), merged, [cv2.IMWRITE_JPEG_QUALITY, 95])
    small = merged if merged.shape[1] == FRAME_W else cv2.resize(merged, (FRAME_W, FRAME_H), interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(tmp), small, [cv2.IMWRITE_JPEG_QUALITY, 95])
    tmp_full.replace(full_path(out_path))
    tmp.replace(out_path)
    return len(imgs)


def grab_frame(urls: str | list[str], out_path: Path, timeout_sec: int = 30, retries: int = 1,
               frames: int = 1) -> Path:
    """截圖存到 out_path（1280x720），原始解析度另存 latest_full.jpg。

    urls 可以給多個串流（例如 [stream1, stream2]）：每一輪先試第一個，失敗再試下一個。
    frames > 1 時抓多張取中位數。retries 是失敗後再來幾輪。全部失敗時丟出 CaptureError。
    """
    import tempfile

    if isinstance(urls, str):
        urls = [urls]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    errors = []
    with tempfile.TemporaryDirectory(prefix="gas_frames_") as tmpdir:
        folder = Path(tmpdir)
        for attempt in range(1, retries + 2):
            for url in urls:
                name = url.rstrip("/").rsplit("/", 1)[-1]
                t0 = time.monotonic()
                ok, err = _ffmpeg_frames(url, folder, frames, timeout_sec)
                if ok:
                    n = _compose(folder, out_path)
                    _say(f"截圖成功（{name}，第 {attempt} 輪，{n} 張合成，{time.monotonic() - t0:.1f} 秒）→ {out_path.name}")
                    return out_path
                errors.append(f"第 {attempt} 輪 {name}：{err}")
                _say(f"截圖失敗 {errors[-1]}")
    raise CaptureError("截圖失敗：\n" + "\n".join(errors))
