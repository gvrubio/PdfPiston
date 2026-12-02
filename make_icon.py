"""Draws PdfPiston's icon (piston pressing a red PDF) as piston.ico / piston.png. Run by the build scripts."""
from PIL import Image, ImageDraw

def draw(n):
    s = n / 256; im = Image.new("RGBA", (n, n), (0, 0, 0, 0)); d = ImageDraw.Draw(im); u = lambda v: round(v * s)
    d.rounded_rectangle([u(8), u(8), u(248), u(248)], radius=u(44), fill=(43, 47, 51, 255))                    # dark tile
    d.rectangle([u(150), u(70), u(222), u(186)], fill=(198, 40, 40, 255), outline=(127, 29, 29, 255), width=max(1, u(3)))  # the red PDF
    d.rectangle([u(36), u(110), u(104), u(146)], outline=(200, 205, 210, 255), width=max(1, u(5)))              # cylinder
    d.rectangle([u(48), u(120), u(138), u(136)], fill=(138, 145, 153, 255), outline=(230, 233, 236, 255), width=max(1, u(2)))  # rod
    d.rectangle([u(132), u(88), u(150), u(168)], fill=(138, 145, 153, 255), outline=(230, 233, 236, 255), width=max(1, u(3)))  # head
    return im

if __name__ == "__main__":
    draw(256).save("piston.png")
    draw(256).save("piston.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("wrote piston.ico, piston.png")
