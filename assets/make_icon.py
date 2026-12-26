"""Generate a crisp modern app icon for Medhat Download Manager."""

from pathlib import Path
from PIL import Image, ImageDraw


def generate_icon(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded square gradient-like layered badge
    draw.rounded_rectangle((12, 12, size - 12, size - 12), radius=54, fill=(14, 165, 233, 255))
    draw.rounded_rectangle((22, 22, size - 22, size - 22), radius=46, fill=(15, 23, 42, 255))

    # Inner subtle accent ring
    draw.rounded_rectangle(
        (28, 28, size - 28, size - 28),
        radius=42,
        outline=(56, 189, 248, 255),
        width=4,
    )

    # Downward download arrow (clean geometric)
    arrow_color = (56, 189, 248, 255)
    # Shaft
    draw.rounded_rectangle((108, 56, 148, 134), radius=10, fill=arrow_color)
    # Arrowhead
    draw.polygon([(72, 120), (184, 120), (128, 180)], fill=(14, 165, 233, 255))

    # Tray bar at bottom
    draw.rounded_rectangle((66, 188, 190, 206), radius=9, fill=(241, 245, 249, 255))

    # Small speed chevrons accent
    draw.rounded_rectangle((114, 42, 142, 48), radius=3, fill=(186, 230, 253, 220))

    png_path = out_dir / "logo.png"
    ico_path = out_dir / "medhat_dm.ico"
    img.save(png_path, "PNG")
    img.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Generated {png_path} and {ico_path}")


if __name__ == "__main__":
    generate_icon(Path(__file__).resolve().parent)
