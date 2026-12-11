"""產生 LINE Bot 大頭貼：深藍底的錶盤 + 瓦斯藍色火焰。執行：uv run python assets/make_icon.py"""

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

S = 1280  # 先畫 2 倍大再縮小，邊緣比較平滑
OUT = Path(__file__).with_name("bot_icon.png")


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(len(a)))


def flame_points(cx, base_y, w, h, n=120):
    """火焰外形：底部圓、頂端尖、微微往右彎。"""
    pts = []
    for i in range(n + 1):
        t = i / n * 2 * math.pi
        x = math.sin(t)
        y = -math.cos(t)  # -1 = 頂端
        if y < 0:  # 上半部收尖並帶一點彎曲
            k = -y
            x *= (1 - k) ** 0.85
            x += 0.18 * k * k
            y *= 1.0
        pts.append((cx + x * w / 2, base_y - h / 2 + y * h / 2))
    return pts


img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

# 背景：深藍漸層圓
bg = Image.new("RGBA", (S, S))
d = ImageDraw.Draw(bg)
for r in range(S // 2, 0, -2):
    t = r / (S / 2)
    d.ellipse([S / 2 - r, S / 2 - r, S / 2 + r, S / 2 + r], fill=lerp((22, 44, 92), (12, 22, 48), t) + (255,))
mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).ellipse([0, 0, S, S], fill=255)
img.paste(bg, (0, 0), mask)

d = ImageDraw.Draw(img)
cx, cy = S / 2, S / 2

# 錶盤刻度（上半圈 240°）
R1, R2 = S * 0.40, S * 0.44
for i in range(25):
    ang = math.radians(150 + i * 10)
    long = i % 4 == 0
    r1 = R1 - (S * 0.03 if long else 0)
    color = (255, 196, 64, 255) if i >= 20 else (150, 190, 255, 255)
    d.line([(cx + r1 * math.cos(ang), cy + r1 * math.sin(ang)),
            (cx + R2 * math.cos(ang), cy + R2 * math.sin(ang))],
           fill=color, width=int(S * (0.016 if long else 0.009)))

# 火焰：外層藍、內層淺藍、核心白，加一點光暈
glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
ImageDraw.Draw(glow).polygon(flame_points(cx, cy + S * 0.30, S * 0.42, S * 0.62), fill=(60, 150, 255, 150))
img = Image.alpha_composite(img, glow.filter(ImageFilter.GaussianBlur(S * 0.03)))
d = ImageDraw.Draw(img)
d.polygon(flame_points(cx, cy + S * 0.28, S * 0.38, S * 0.58), fill=(38, 120, 255, 255))
d.polygon(flame_points(cx, cy + S * 0.27, S * 0.26, S * 0.40), fill=(110, 200, 255, 255))
d.polygon(flame_points(cx, cy + S * 0.26, S * 0.13, S * 0.20), fill=(235, 248, 255, 255))

# 爐口：火焰下方一條橫線
d.rounded_rectangle([cx - S * 0.22, cy + S * 0.30, cx + S * 0.22, cy + S * 0.335],
                    radius=S * 0.017, fill=(200, 210, 230, 255))

img.resize((640, 640), Image.LANCZOS).save(OUT)
print(f"已產生 {OUT}（640x640）")
