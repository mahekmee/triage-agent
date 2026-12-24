"""Generate the original monochrome landscape backdrop used by the static UI.

Optional dev tool (Pillow + numpy; not needed at runtime or in CI).
Usage: python scripts/build_ui_background.py
Output: ui/assets/background.webp
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

WIDTH = 2400
HEIGHT = 1350
OUT = Path(__file__).resolve().parent.parent / "ui" / "assets" / "background.webp"
SEED = 20261224


def smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def smooth_noise_2d(
    width: int,
    height: int,
    cell: float,
    rng: np.random.Generator,
    stretch_x: float = 1.0,
) -> np.ndarray:
    grid_w = max(2, int(round(width / (cell * stretch_x))) + 2)
    grid_h = max(2, int(round(height / cell)) + 2)
    grid = rng.random((grid_h, grid_w), dtype=np.float32)
    img = Image.fromarray((grid * 255).astype(np.uint8), mode="L").resize(
        (width, height), Image.Resampling.BICUBIC
    )
    return np.asarray(img, dtype=np.float32) / 255.0


def fbm_2d(
    width: int,
    height: int,
    cell: float,
    octaves: int,
    rng: np.random.Generator,
    gain: float = 0.5,
    stretch_x: float = 1.0,
) -> np.ndarray:
    total = np.zeros((height, width), dtype=np.float32)
    amp = 1.0
    norm = 0.0
    current = cell
    for _ in range(octaves):
        total += amp * smooth_noise_2d(width, height, current, rng, stretch_x)
        norm += amp
        amp *= gain
        current = max(2.0, current * 0.5)
    return total / norm


def smooth_noise_1d(width: int, cell: float, rng: np.random.Generator) -> np.ndarray:
    grid_w = max(2, int(round(width / cell)) + 2)
    grid = rng.random(grid_w, dtype=np.float32)
    img = Image.fromarray((grid * 255)[None, :].astype(np.uint8), mode="L").resize(
        (width, 1), Image.Resampling.BICUBIC
    )
    return np.asarray(img, dtype=np.float32)[0] / 255.0


def fbm_1d(
    width: int, cell: float, octaves: int, rng: np.random.Generator, gain: float = 0.5
) -> np.ndarray:
    total = np.zeros(width, dtype=np.float32)
    amp = 1.0
    norm = 0.0
    current = cell
    for _ in range(octaves):
        total += amp * smooth_noise_1d(width, current, rng)
        norm += amp
        amp *= gain
        current = max(2.0, current * 0.5)
    return total / norm


def build() -> Image.Image:
    rng = np.random.default_rng(SEED)
    x = np.linspace(0.0, 1.0, WIDTH, dtype=np.float32)[None, :]
    y = np.linspace(0.0, 1.0, HEIGHT, dtype=np.float32)[:, None]

    # Sky: deep graphite with a soft diffused haze near the horizon.
    sky = np.full((HEIGHT, WIDTH), 0.028, dtype=np.float32)
    sky += 0.13 * np.exp(-(((x - 0.70) / 0.36) ** 2 + ((y - 0.38) / 0.34) ** 2))
    sky += 0.055 * np.exp(-(((y - 0.56) / 0.15) ** 2))
    clouds = fbm_2d(WIDTH, HEIGHT, 240, 5, rng, gain=0.55, stretch_x=2.4)
    sky += (clouds - 0.45) * 0.075 * (1.0 - 0.45 * y)
    canvas = sky

    tex_a = fbm_2d(WIDTH, HEIGHT, 42, 5, rng, gain=0.55)
    tex_b = fbm_2d(WIDTH, HEIGHT, 9, 4, rng, gain=0.5, stretch_x=0.35)
    micro = smooth_noise_2d(WIDTH, HEIGHT, 2.4, rng, stretch_x=0.6)

    def add_ridge(
        ridge_y: np.ndarray,
        color: float,
        fog: float,
        texture: float,
        haze_strength: float = 0.55,
        edge_soft: float = 0.0025,
    ) -> None:
        nonlocal canvas
        ridge_y = np.asarray(ridge_y, dtype=np.float32).reshape(1, -1)
        depth = y - ridge_y
        mask = smoothstep(0.0, edge_soft, depth)
        body = np.full((HEIGHT, WIDTH), color, dtype=np.float32)
        body += (tex_a - 0.5) * texture * 1.6
        body += (tex_b - 0.5) * texture * 0.9
        body += (micro - 0.5) * texture * 0.25
        # Light catches the upper edge of the rock face slightly.
        rim = np.exp(-np.maximum(depth, 0.0) / 0.018) * 0.032
        body += rim
        valley_haze = (
            (1.0 - smoothstep(0.0, 0.11, np.maximum(depth, 0.0))) * 0.18
            + smoothstep(0.62, 0.98, y) * haze_strength
        )
        valley_haze = np.clip(valley_haze, 0.0, 0.85)
        layer = body * (1.0 - valley_haze) + fog * valley_haze
        canvas = canvas * (1.0 - mask) + layer * mask

    # Far misty ridges.
    ridge = 0.535 - 0.085 * (fbm_1d(WIDTH, 380, 5, rng) - 0.32)
    add_ridge(ridge, color=0.20, fog=0.225, texture=0.035, haze_strength=0.60)
    ridge = 0.585 - 0.115 * (fbm_1d(WIDTH, 300, 5, rng) - 0.34)
    add_ridge(ridge, color=0.125, fog=0.185, texture=0.045, haze_strength=0.58)
    ridge = 0.645 - 0.105 * (fbm_1d(WIDTH, 240, 5, rng) - 0.35)
    add_ridge(ridge, color=0.075, fog=0.135, texture=0.050, haze_strength=0.52)

    # Floating fog bands across the valley.
    fog_band = np.exp(-(((y - 0.735) / 0.055) ** 2))
    fog_noise = fbm_2d(WIDTH, HEIGHT, 110, 4, rng, gain=0.55, stretch_x=3.4)
    band = fog_band * smoothstep(0.34, 0.82, fog_noise) * 0.20
    canvas = canvas + band * (0.42 - canvas)

    # Rock cliff rising on the right, with a rough face.
    cliff_shape = smoothstep(0.46, 0.90, x)
    cliff_noise = fbm_1d(WIDTH, 150, 5, rng) - 0.5
    cliff_rough = fbm_1d(WIDTH, 34, 4, rng) - 0.5
    cliff_y = (
        0.93
        - 0.72 * cliff_shape
        + cliff_noise * 0.16
        + cliff_rough * 0.055 * (0.25 + cliff_shape)
    )
    add_ridge(
        cliff_y.astype(np.float32),
        color=0.050,
        fog=0.095,
        texture=0.075,
        haze_strength=0.32,
        edge_soft=0.002,
    )

    # Foreground dark shoreline / water at the bottom.
    shore_y = 0.845 - 0.055 * (fbm_1d(WIDTH, 320, 5, rng) - 0.4)
    add_ridge(
        shore_y.astype(np.float32),
        color=0.026,
        fog=0.060,
        texture=0.030,
        haze_strength=0.25,
    )
    water_noise = fbm_2d(WIDTH, HEIGHT, 70, 4, rng, gain=0.5, stretch_x=4.2)
    water = smoothstep(0.84, 0.92, y)
    canvas = canvas + water * (0.030 + (water_noise - 0.45) * 0.045 - canvas) * 0.85

    # Subtle low-key light shaft through the mist on the right.
    beam = np.exp(-(((x - 0.72) + (y - 0.15) * 0.35) / 0.16) ** 2)
    beam *= smoothstep(0.02, 0.28, y) * (1.0 - smoothstep(0.52, 0.82, y))
    canvas += beam * 0.026

    # Grade: darken edges and the left-side text zone, keep it strictly neutral.
    vignette = 1.0 - 0.42 * (((x - 0.52) * 1.35) ** 2 + ((y - 0.46) * 1.05) ** 2)
    vignette = np.clip(vignette, 0.35, 1.0)
    left_scrim = 1.0 - 0.30 * smoothstep(0.62, 0.0, x) * smoothstep(0.95, 0.15, y)
    canvas = np.clip(canvas * vignette * left_scrim, 0.0, 1.0)

    # Soften into a painterly finish, then add fine film grain.
    arr = (canvas * 255.0).astype(np.uint8)
    blur = Image.fromarray(arr, mode="L").filter(ImageFilter.GaussianBlur(radius=0.6))
    smooth = np.asarray(blur, dtype=np.float32)
    grain = rng.normal(0.0, 2.8, (HEIGHT, WIDTH)).astype(np.float32)
    final = np.clip(smooth + grain, 0, 255).astype(np.uint8)
    return Image.fromarray(final, mode="L")


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    image = build()
    image.save(OUT, format="WEBP", quality=82, method=6)
    print(f"wrote {OUT.relative_to(OUT.parent.parent.parent)} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
