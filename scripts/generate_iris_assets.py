"""Generate original IRIS PNG/ICO/splash raster assets with Pillow."""

from __future__ import annotations

import math
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(__file__).resolve().parent.parent / "assets" / "iris"
OUT.mkdir(parents=True, exist_ok=True)


def draw_iris_icon(size: int = 1024) -> Image.Image:
    cx = cy = size // 2
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Dark obsidian-navy rounded squircle backdrop
    pad = int(size * 0.03)
    radius = int(size * 0.21)
    draw.rounded_rectangle(
        (pad, pad, size - pad, size - pad),
        radius=radius,
        fill=(4, 9, 20, 255),
        outline=(20, 48, 92, 255),
        width=max(2, int(size * 0.008)),
    )

    # Radial glow layer
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for step in range(40, 0, -1):
        t = step / 40.0
        r = int(size * 0.36 * t)
        alpha = int(34 * (1 - t) ** 1.4 + 4)
        gd.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(0, 175, 255, alpha))
    glow = glow.filter(ImageFilter.GaussianBlur(size * 0.025))
    img = Image.alpha_composite(img, glow)

    # Arcs and rings layer
    arcs = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ad = ImageDraw.Draw(arcs)

    # Subtle outer segmented ticks
    outer_r = int(size * 0.39)
    for i in range(36):
        a0 = i * 10
        a1 = a0 + 4.5
        ad.arc(
            (cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r),
            start=a0,
            end=a1,
            fill=(30, 80, 150, 180),
            width=max(2, int(size * 0.006)),
        )

    # Primary luminous arcs
    ring_r = int(size * 0.34)
    w_main = max(3, int(size * 0.022))
    ad.arc(
        (cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r),
        start=-88,
        end=22,
        fill=(0, 229, 255, 255),
        width=w_main,
    )
    ad.arc(
        (cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r),
        start=42,
        end=165,
        fill=(41, 121, 255, 255),
        width=w_main,
    )
    ad.arc(
        (cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r),
        start=185,
        end=255,
        fill=(0, 210, 255, 220),
        width=max(2, int(size * 0.013)),
    )

    # Geometric aperture chevrons
    for k in range(6):
        ang = math.radians(k * 60 - 90)
        a_mid = ang + math.radians(24)
        a_in = ang + math.radians(14)
        p1 = (cx + math.cos(ang) * size * 0.27, cy + math.sin(ang) * size * 0.27)
        p2 = (cx + math.cos(a_mid) * size * 0.20, cy + math.sin(a_mid) * size * 0.20)
        p3 = (cx + math.cos(a_in) * size * 0.14, cy + math.sin(a_in) * size * 0.14)
        ad.line([p1, p2, p3], fill=(0, 229, 255, 165), width=max(2, int(size * 0.008)), joint="curve")

    # Mid data ring
    mid_r = int(size * 0.23)
    ad.ellipse(
        (cx - mid_r, cy - mid_r, cx + mid_r, cy + mid_r),
        outline=(41, 121, 255, 210),
        width=max(2, int(size * 0.008)),
    )

    # Cardinal sensor nodes
    node_r = max(2, int(size * 0.012))
    for k in range(4):
        ang = math.radians(k * 90)
        nx = cx + math.cos(ang) * outer_r
        ny = cy + math.sin(ang) * outer_r
        ad.ellipse((nx - node_r, ny - node_r, nx + node_r, ny + node_r), fill=(0, 229, 255, 255))

    arcs_glow = arcs.filter(ImageFilter.GaussianBlur(size * 0.012))
    img = Image.alpha_composite(img, arcs_glow)
    img = Image.alpha_composite(img, arcs)

    # Precision optical core
    core = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    cd = ImageDraw.Draw(core)
    r_shell = int(size * 0.105)
    r_iris = int(size * 0.056)
    r_pupil = int(size * 0.025)
    cd.ellipse(
        (cx - r_shell, cy - r_shell, cx + r_shell, cy + r_shell),
        fill=(6, 18, 38, 255),
        outline=(0, 229, 255, 255),
        width=max(2, int(size * 0.01)),
    )
    cd.ellipse((cx - r_iris, cy - r_iris, cx + r_iris, cy + r_iris), fill=(0, 229, 255, 255))
    cd.ellipse((cx - r_pupil, cy - r_pupil, cx + r_pupil, cy + r_pupil), fill=(232, 253, 255, 255))

    core_glow = core.filter(ImageFilter.GaussianBlur(size * 0.018))
    img = Image.alpha_composite(img, core_glow)
    img = Image.alpha_composite(img, core)
    return img


def draw_splash(icon: Image.Image) -> Image.Image:
    w, h = 1280, 640
    img = Image.new("RGBA", (w, h), (3, 6, 14, 255))
    draw = ImageDraw.Draw(img)

    # Subtle radial navy backdrop
    bg = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bg)
    for i in range(36, 0, -1):
        t = i / 36.0
        rx, ry = int(580 * t), int(340 * t)
        bd.ellipse((320 - rx, h // 2 - ry, 320 + rx, h // 2 + ry), fill=(12, 34, 78, int(22 * (1 - t) + 2)))
    bg = bg.filter(ImageFilter.GaussianBlur(40))
    img = Image.alpha_composite(img, bg)

    # Subtle grid lines
    grid = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid)
    for x in range(0, w, 64):
        gd.line((x, 0, x, h), fill=(20, 48, 92, 28), width=1)
    for y in range(0, h, 64):
        gd.line((0, y, w, y), fill=(20, 48, 92, 28), width=1)
    img = Image.alpha_composite(img, grid)

    # Paste IRIS icon
    emblem = icon.resize((320, 320), Image.Resampling.LANCZOS)
    img.alpha_composite(emblem, (110, (h - 320) // 2))

    # Text block
    def load_font(size: int, bold: bool = False):
        candidates = [
            "C:/Windows/Fonts/segoeuib.ttf" if bold else "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
        ]
        for c in candidates:
            if Path(c).exists():
                return ImageFont.truetype(c, size)
        return ImageFont.load_default()

    draw = ImageDraw.Draw(img)
    f_title = load_font(96, bold=True)
    f_sub = load_font(28, bold=False)
    f_tag = load_font(20, bold=False)

    x_text = 485
    draw.text((x_text, 195), "I R I S", font=f_title, fill=(235, 247, 255, 255))
    draw.line((x_text, 316, x_text + 390, 316), fill=(0, 229, 255, 220), width=3)
    draw.text((x_text, 336), "Intelligent Responsive Interactive System", font=f_sub, fill=(140, 178, 224, 255))
    draw.text(
        (x_text, 392),
        "Windows AI Desktop Assistant  •  Voice, Automation & Gemini AI",
        font=f_tag,
        fill=(0, 229, 255, 220),
    )
    draw.text(
        (x_text, 434),
        "Maintained by Kolusu Poorna Sai Rahul  •  v1.0.0",
        font=f_tag,
        fill=(108, 134, 172, 230),
    )
    return img


def main() -> None:
    master = draw_iris_icon(1024)
    master.resize((512, 512), Image.Resampling.LANCZOS).save(OUT / "iris-512.png")
    master.resize((256, 256), Image.Resampling.LANCZOS).save(OUT / "iris-256.png")
    master.resize((128, 128), Image.Resampling.LANCZOS).save(OUT / "iris-128.png")
    master.save(
        OUT / "iris.ico",
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    splash = draw_splash(master)
    splash.convert("RGB").save(OUT / "iris-splash.png", optimize=True)
    # Also copy logo SVG into UI dir when created
    print(f"Generated IRIS assets in {OUT}")


if __name__ == "__main__":
    main()
