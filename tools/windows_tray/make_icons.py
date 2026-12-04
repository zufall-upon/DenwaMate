# Regenerate the DenwaMate icons from the original artwork.
#   python make_icons.py        (needs Pillow; only resampling, the artwork is unchanged)
import io
import struct
from pathlib import Path
from PIL import Image, ImageFilter

HERE = Path(__file__).resolve().parent
ART = HERE / "denwamate-icon-original.png"
ASSETS = HERE.parent / "windows_phone" / "Assets"
ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 256)
# Small sizes lose their edges to resampling: a light unsharp mask only there.
SHARPEN = {16: 90, 20: 80, 24: 65, 32: 45, 40: 30, 44: 25, 48: 20, 50: 20}


def artwork():
    image = Image.open(ART).convert("RGBA")
    # Trim only the transparent margin (ignoring near-invisible specks).
    left, top, right, bottom = image.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
    side = round(max(right - left, bottom - top) * 1.02)
    x, y = (left + right - side) // 2, (top + bottom - side) // 2
    return image.crop((x, y, x + side, y + side))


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


def main():
    image = artwork()
    entries = [(size, png(scaled(image, size)) if size == 256 else dib(scaled(image, size)))
               for size in ICON_SIZES]
    offset = 6 + 16 * len(entries)
    table, body = b"", b""
    for size, data in entries:
        table += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset + len(body))
        body += data
    (HERE / "denwamate.ico").write_bytes(struct.pack("<HHH", 0, 1, len(entries)) + table + body)
    for name, size in (("Logo44", 44), ("StoreLogo", 50), ("Logo150", 150)):
        (ASSETS / (name + ".png")).write_bytes(png(scaled(image, size)))


if __name__ == "__main__":
    main()
