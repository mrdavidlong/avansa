"""Render avansa-icon.svg to a PNG at an arbitrary size.

We don't ship a real SVG rasterizer (no librsvg / Inkscape installed); macOS's
qlmanage is broken for SVGs — it ignores the canvas size and renders at the
SVG's declared content units, producing a tile in the top-left with white
fill everywhere else. That's the bug that put a tiny "A" inside an empty
white square on the Google OAuth consent screen (see tasks/lessons.md L13).

This script draws the same shapes directly with PIL so the output PNG always
fills the requested frame. Vertex coordinates below are from
avansa-icon.svg in 64-unit content space; we scale by (size / 64).

Usage:
    python3 web/landing/render_icon.py            # default: 120x120
    python3 web/landing/render_icon.py 256        # any size
    python3 web/landing/render_icon.py 120 out.png

Run from repo root or this directory.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

# Colors lifted verbatim from avansa-icon.svg.
NAVY = (11, 26, 54, 255)    # #0B1A36
WHITE = (255, 255, 255, 255)
TRANSPARENT = (0, 0, 0, 0)

# Geometry in the SVG's 64-unit content space. Scaled by (size/64) at render time.
TILE_RADIUS_U = 16  # rounded-rect corner radius

# Outer "A" polygon from path d="M16 50 L29.6 14 H36.1 L49 50 H40.4 L38.1 43 H26.4 L24 50 Z"
A_OUTER_U = [
    (16, 50), (29.6, 14), (36.1, 14), (49, 50),
    (40.4, 50), (38.1, 43), (26.4, 43), (24, 50),
]

# Inner crossbar cutout from path d="M28.9 35.5 H35.7 L32.4 24.9 Z"
A_CUTOUT_U = [(28.9, 35.5), (35.7, 35.5), (32.4, 24.9)]


def render(size: int) -> Image.Image:
    """Return an RGBA PIL Image of the Avansa icon at `size`x`size`."""
    scale = size / 64.0

    img = Image.new("RGBA", (size, size), TRANSPARENT)
    draw = ImageDraw.Draw(img)

    # Navy rounded tile filling the full canvas.
    draw.rounded_rectangle(
        (0, 0, size - 1, size - 1),
        radius=int(TILE_RADIUS_U * scale),
        fill=NAVY,
    )
    # White "A".
    draw.polygon([(x * scale, y * scale) for x, y in A_OUTER_U], fill=WHITE)
    # Navy crossbar cutout (drawn in the tile color = visual "hole" in the A).
    draw.polygon([(x * scale, y * scale) for x, y in A_CUTOUT_U], fill=NAVY)

    return img


def main() -> None:
    size = int(sys.argv[1]) if len(sys.argv) > 1 else 120
    here = Path(__file__).resolve().parent
    default_out = here / f"avansa-icon-{size}.png"
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else default_out

    render(size).save(out, "PNG")
    print(f"wrote {out} ({size}x{size})")


if __name__ == "__main__":
    main()
