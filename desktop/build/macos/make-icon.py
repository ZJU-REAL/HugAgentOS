# Usage: python3 make-icon.py <logo.png> <icon.icns>
# macOS app icon: logo on a white rounded square (radius 185) (Apple 1024 grid: 824 body at 100).
import subprocess, sys, tempfile
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter
src, out = sys.argv[1], sys.argv[2]
S = 4  # supersampling
N = 1024
body, off = 824, 100
def rounded(size, r):
    big = size * S
    m = Image.new('L', (big, big), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, big - 1, big - 1), radius=r * S, fill=255)
    return m.resize((size, size), Image.LANCZOS)
mask = rounded(body, 185)
canvas = Image.new('RGBA', (N, N), (0, 0, 0, 0))
# soft shadow (Big Sur grid style)
shadow = Image.new('RGBA', (N, N), (0, 0, 0, 0))
sh = Image.new('RGBA', (body, body), (0, 0, 0, 70))
shadow.paste(sh, (off, off + 12), mask)
shadow = shadow.filter(ImageFilter.GaussianBlur(14))
canvas = Image.alpha_composite(canvas, shadow)
white = Image.new('RGBA', (body, body), (255, 255, 255, 255))
layer = Image.new('RGBA', (N, N), (0, 0, 0, 0))
layer.paste(white, (off, off), mask)
canvas = Image.alpha_composite(canvas, layer)
logo = Image.open(src).convert('RGBA')
logo = logo.crop(logo.getbbox())
target_w = int(body * 0.66)
logo = logo.resize((target_w, int(logo.height * target_w / logo.width)), Image.LANCZOS)
lx = (N - logo.width) // 2
ly = (N - logo.height) // 2
canvas.alpha_composite(logo, (lx, ly))
with tempfile.TemporaryDirectory() as tmp:
    iconset = Path(tmp) / 'icon.iconset'
    iconset.mkdir()
    for base in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            suffix = '@2x' if scale == 2 else ''
            canvas.resize((base * scale, base * scale), Image.LANCZOS).save(iconset / f'icon_{base}x{base}{suffix}.png')
    subprocess.run(['iconutil', '-c', 'icns', '-o', out, str(iconset)], check=True)
