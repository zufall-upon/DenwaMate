# Regenerate every DenwaMate icon from the one original artwork.
#   python make_icons.py        (needs Pillow; only resampling, the artwork is unchanged)
#
# The artwork (docs/images/denwamate-icon.png) is used whole: it is neither
# redrawn nor cropped. Small sizes get a light unsharp mask only. The same
# artwork and Pillow version always give the same bytes (no timestamps).
import io
import struct
from pathlib import Path
from PIL import Image, ImageFilter

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ART = ROOT / "docs" / "images" / "denwamate-icon.png"
ASSETS = HERE.parent / "windows_phone" / "Assets"
# Windows: tray, windows, DenwaMate.exe and its shortcuts (one .ico file).
ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 256)
# The reception screen's favicon.
FAVICON_SIZES = (16, 32, 48)
# Small sizes lose their edges to resampling: a light unsharp mask only there.
SHARPEN = {16: 90, 20: 80, 24: 65, 32: 45, 40: 30, 44: 25, 48: 20, 50: 20}


def artwork():
    image = Image.open(ART)
    image.load()
    if image.size[0] != image.size[1]:
        raise ValueError("the icon artwork must be square")
    return image.convert("RGBA")


def scaled(image, size):
    result = image.resize((size, size), Image.LANCZOS)
    if size in SHARPEN:
        alpha = result.getchannel("A")
        result = result.filter(ImageFilter.UnsharpMask(radius=0.6, percent=SHARPEN[size], threshold=0))
        result.putalpha(alpha)
    return result


def png(image):
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    return out.getvalue()


def dib(image):
    size = image.width
    pixels = image.transpose(Image.FLIP_TOP_BOTTOM).tobytes("raw", "BGRA")
    stride = (size + 31) // 32 * 4
    mask = bytearray(stride * size)
    alpha = image.transpose(Image.FLIP_TOP_BOTTOM).getchannel("A").load()
    for row in range(size):
        for column in range(size):
            if not alpha[column, row]:
                mask[row * stride + column // 8] |= 0x80 >> (column % 8)
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, len(pixels) + len(mask), 0, 0, 0, 0)
    return header + pixels + bytes(mask)


def ico(image, sizes):
    entries = [(size, png(scaled(image, size)) if size == 256 else dib(scaled(image, size))) for size in sizes]
    offset = 6 + 16 * len(entries)
    table, body = b"", b""
    for size, data in entries:
        table += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset + len(body))
        body += data
    return struct.pack("<HHH", 0, 1, len(entries)) + table + body


def outputs(image):
    """Every generated file, relative to the repository root."""
    files = {"tools/windows_tray/denwamate.ico": ico(image, ICON_SIZES),
             "web/favicon.ico": ico(image, FAVICON_SIZES),
             "web/apple-touch-icon.png": png(scaled(image, 180)),
             "installer/ubuntu/denwamate.png": png(scaled(image, 256))}
    for name, size in (("Logo44", 44), ("StoreLogo", 50), ("Logo150", 150)):
        files[f"tools/windows_phone/Assets/{name}.png"] = png(scaled(image, size))
    return files


def main():
    for name, data in outputs(artwork()).items():
        (ROOT / name).write_bytes(data)


if __name__ == "__main__":
    main()