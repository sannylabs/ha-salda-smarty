"""Draw the integration's brand icon: a cross-flow heat exchanger with warm and cool air.

Original artwork (not Salda's logo). Home Assistant 2026.x shows it from
custom_components/salda_smarty/brand/. Needs Pillow (Home Assistant's test venv has it):

    .venv-ha/bin/python docs/make_brand_icon.py
"""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parents[1] / 'custom_components' / 'salda_smarty' / 'brand'
S = 2048                      # drawn large, then scaled down for smooth edges
TOP, BOTTOM = (22, 122, 158), (10, 72, 100)
WARM, COOL, PLATE = (255, 178, 64), (140, 220, 255), (255, 255, 255)


def lerp(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def draw():
    img = Image.new('RGBA', (S, S), (0, 0, 0, 0))

    # Rounded square with a gentle top-to-bottom gradient.
    margin, radius = round(S * 0.04), round(S * 0.22)
    mask = Image.new('L', (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle((margin, margin, S - margin, S - margin), radius, fill=255)
    gradient = Image.new('RGBA', (S, S))
    g = ImageDraw.Draw(gradient)
    for y in range(S):
        g.line((0, y, S, y), fill=lerp(TOP, BOTTOM, y / (S - 1)) + (255,))
    img.paste(gradient, (0, 0), mask)

    d = ImageDraw.Draw(img)
    c = S / 2

    # The heat exchanger: a plate block seen end-on (a diamond).
    k = S * 0.19
    diamond = [(c, c - k), (c + k, c), (c, c + k), (c - k, c), (c, c - k)]
    d.line(diamond, fill=PLATE, width=round(S * 0.045), joint='curve')

    def arrow(start, end, colour):
        (x0, y0), (x1, y1) = start, end
        shaft, head_len, head_half = S * 0.075, S * 0.14, S * 0.11
        if y0 == y1:   # horizontal, pointing right
            d.rectangle((x0, y0 - shaft / 2, x1 - head_len + 1, y0 + shaft / 2), fill=colour)
            d.polygon([(x1 - head_len, y1 - head_half), (x1, y1), (x1 - head_len, y1 + head_half)], fill=colour)
        else:          # vertical, pointing up
            d.rectangle((x0 - shaft / 2, y1 + head_len - 1, x0 + shaft / 2, y0), fill=colour)
            d.polygon([(x1 - head_half, y1 + head_len), (x1, y1), (x1 + head_half, y1 + head_len)], fill=colour)

    lo, hi = S * 0.15, S * 0.85
    arrow((c, hi), (c, lo), COOL)                      # fresh outdoor air going up
    arrow((lo, c), (hi, c), WARM)                      # warm extract air crossing it
    return img


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    big = draw()
    for name, size in (('icon.png', 256), ('icon@2x.png', 512)):
        big.resize((size, size), Image.LANCZOS).save(OUT / name, optimize=True)
        print(OUT / name)


if __name__ == '__main__':
    main()
