import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PIL import Image, ImageDraw

from spriteatlas.core import (
    PAGE_SIZES,
    collect_folder,
    expand_edges,
    load_sprite,
    pack_sprites,
    render_pages,
    unique_names,
    write_outputs,
)

BASE = {
    "page_size": 256,
    "padding": 2,
    "extrude": 0,
    "trim": False,
    "rotate": True,
    "pow2_only": True,
    "format": "json",
    "godot_path": "res://art/atlas/",
}


def make_image(size, color, offset=(0, 0), full=None, shape="rect"):
    full = full or size
    img = Image.new("RGBA", full, (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    x0, y0 = offset
    x1, y1 = x0 + size[0] - 1, y0 + size[1] - 1
    if shape == "ellipse":
        draw.ellipse([x0, y0, x1, y1], fill=color)
    else:
        draw.rectangle([x0, y0, x1, y1], fill=color)
    return img


def load_all(files):
    sprites = []
    for name, image in files:
        path = Path(tempfile.mkdtemp()) / f"{name}.png"
        image.save(path)
        sprites.append(load_sprite(name, path))
    return sprites


def unpack(atlas: Image.Image, entry: dict) -> Image.Image:
    frame = entry["frame"]
    cropped = atlas.crop((frame["x"], frame["y"], frame["x"] + frame["w"], frame["y"] + frame["h"]))
    if entry["rotated"]:
        cropped = cropped.transpose(Image.Transpose.ROTATE_90)
    source = entry["sourceSize"]
    restored = Image.new("RGBA", (source["w"], source["h"]), (0, 0, 0, 0))
    src = entry["spriteSourceSize"]
    restored.paste(cropped, (src["x"], src["y"]), cropped)
    return restored


class PackingTests(unittest.TestCase):
    def test_no_overlap_and_inside_page(self):
        files = [(f"s{i}", make_image((40 + i * 7, 30 + i * 5), (i * 30, 100, 150, 255))) for i in range(8)]
        result = pack_sprites(load_all(files), BASE)
        for page in result.pages:
            rects = [(p.x, p.y, p.x + p.w, p.y + p.h) for p in page]
            for x0, y0, x1, y1 in rects:
                self.assertTrue(0 <= x0 < x1 <= 256)
                self.assertTrue(0 <= y0 < y1 <= 256)
            for i in range(len(rects)):
                for j in range(i + 1, len(rects)):
                    a, b = rects[i], rects[j]
                    overlap = a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]
                    self.assertFalse(overlap, f"overlap {a} {b}")

    def test_padding_respected(self):
        files = [(f"s{i}", make_image((50, 50), (200, 50, 50, 255))) for i in range(4)]
        settings = {**BASE, "padding": 6}
        result = pack_sprites(load_all(files), settings)
        rects = [(p.x, p.y, p.x + p.w, p.y + p.h) for page in result.pages for p in page]
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                a, b = rects[i], rects[j]
                separated = (
                    a[2] + 6 <= b[0] or b[2] + 6 <= a[0] or a[3] + 6 <= b[1] or b[3] + 6 <= a[1]
                )
                self.assertTrue(separated, f"padding broken {a} {b}")

    def test_extrude_pixels(self):
        img = Image.new("RGBA", (3, 2))
        pixels = [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255),
                  (255, 255, 0, 255), (0, 255, 255, 255), (255, 0, 255, 255)]
        img.putdata(pixels)
        expanded = expand_edges(img, 2)
        self.assertEqual(expanded.size, (7, 6))
        self.assertEqual(expanded.getpixel((2, 0)), pixels[0])  # top row copied up
        self.assertEqual(expanded.getpixel((6, 2)), pixels[2])  # right column copied right
        self.assertEqual(expanded.getpixel((0, 0)), pixels[0])  # corner
        self.assertEqual(expanded.getpixel((3, 3)), pixels[4])  # center untouched

    def test_unpack_json_pixel_perfect_with_trim_and_rotation(self):
        files = [
            ("hero", make_image((60, 40), (255, 80, 80, 255), offset=(10, 5), full=(80, 50), shape="ellipse")),
            ("long", make_image((110, 25), (80, 255, 80, 255))),
            ("small", make_image((17, 53), (80, 80, 255, 255))),
        ]
        sprites = load_all(files)
        settings = {**BASE, "trim": True, "page_size": 256, "rotate": True}
        result = pack_sprites(sprites, settings)
        atlas = render_pages(result)[0]
        out = Path(tempfile.mkdtemp())
        write_outputs(result, sprites, out, "json")
        data = json.loads((out / "atlas.json").read_text(encoding="utf-8"))
        originals = {name: img for name, img in files}
        for name, entry in data["frames"].items():
            restored = unpack(atlas, entry)
            self.assertEqual(restored.tobytes(), originals[name].tobytes(), name)

    def test_duplicates_placed_once(self):
        img = make_image((60, 40), (255, 200, 0, 255))
        sprites = load_all([("one", img), ("two", img.copy())])
        result = pack_sprites(sprites, BASE)
        placed = [p for page in result.pages for p in page]
        self.assertEqual(len(placed), 1)
        self.assertEqual(sorted(placed[0].names), ["one", "two"])
        out = Path(tempfile.mkdtemp())
        write_outputs(result, sprites, out, "json")
        data = json.loads((out / "atlas.json").read_text(encoding="utf-8"))
        self.assertEqual(data["frames"]["one"]["frame"], data["frames"]["two"]["frame"])

    def test_more_than_one_page(self):
        files = [(f"s{i}", make_image((200, 200), (i * 20, 120, 200, 255))) for i in range(3)]
        result = pack_sprites(load_all(files), BASE)
        self.assertGreater(len(result.pages), 1)

    def test_repeat_run_identical_png(self):
        files = [(f"s{i}", make_image((50, 35), (i * 40, 90, 160, 255))) for i in range(5)]
        sprites = load_all(files)
        first = render_pages(pack_sprites(sprites, BASE))[0]
        second = render_pages(pack_sprites(sprites, BASE))[0]
        b1, b2 = io.BytesIO(), io.BytesIO()
        first.save(b1, format="PNG")
        second.save(b2, format="PNG")
        self.assertEqual(b1.getvalue(), b2.getvalue())

    def test_too_large_sprite_is_error_others_pack(self):
        files = [
            ("huge", make_image((300, 50), (255, 0, 0, 255))),
            ("ok", make_image((40, 40), (0, 255, 0, 255))),
        ]
        result = pack_sprites(load_all(files), BASE)
        self.assertEqual(result.too_large, ["huge"])
        placed = [n for page in result.pages for p in page for n in p.names]
        self.assertEqual(placed, ["ok"])

    def test_broken_and_unsupported_files(self):
        folder = Path(tempfile.mkdtemp())
        broken = folder / "broken.png"
        broken.write_bytes(b"not a png at all")
        text = folder / "notes.txt"
        text.write_text("hello", encoding="utf-8")
        good_path = folder / "good.png"
        make_image((30, 30), (10, 20, 30, 255)).save(good_path)
        sprites = [load_sprite(p.with_suffix("").name, p) for p in (broken, text, good_path)]
        self.assertEqual(sprites[0].status, "error")
        self.assertEqual(sprites[1].status, "unsupported")
        self.assertEqual(sprites[2].status, "ok")
        result = pack_sprites(sprites, BASE)
        placed = [n for page in result.pages for p in page for n in p.names]
        self.assertEqual(placed, ["good"])

    def test_palette_and_16bit_png_load(self):
        folder = Path(tempfile.mkdtemp())
        palette = Image.new("P", (24, 24), 1)
        palette_path = folder / "pal.png"
        palette.save(palette_path)
        gray16 = Image.new("I;16", (20, 20), 40000)
        gray16_path = folder / "gray16.png"
        gray16.save(gray16_path)
        self.assertEqual(load_sprite("pal", palette_path).status, "ok")
        loaded = load_sprite("gray16", gray16_path)
        self.assertEqual(loaded.status, "ok")
        self.assertEqual(loaded.image.size, (20, 20))

    def test_same_names_get_suffix(self):
        folder = Path(tempfile.mkdtemp())
        (folder / "a").mkdir()
        (folder / "b").mkdir()
        for sub in ("a", "b"):
            make_image((20, 20), (90, 90, 90, 255)).save(folder / sub / "hero.png")
        named = unique_names(collect_folder(folder))
        # Same relative names only collide when collected from two roots.
        first = collect_folder(folder / "a")
        second = collect_folder(folder / "b")
        merged = unique_names(first + second)
        self.assertEqual([n for n, _ in merged], ["hero", "hero_2"])
        self.assertEqual(len(named), 2)

    def test_godot_tres_region_and_margin(self):
        files = [("hero", make_image((40, 30), (255, 100, 0, 255), offset=(7, 3), full=(54, 36)))]
        sprites = load_all(files)
        settings = {**BASE, "trim": True, "format": "godot", "rotate": True}
        result = pack_sprites(sprites, settings)
        self.assertFalse(result.pages[0][0].rotated)
        out = Path(tempfile.mkdtemp())
        write_outputs(result, sprites, out, "godot", "res://art/atlas/")
        tres = (out / "hero.tres").read_text(encoding="utf-8")
        placed = result.pages[0][0]
        self.assertIn(f"region = Rect2({placed.x}, {placed.y}, 40, 30)", tres)
        self.assertIn("margin = Rect2(7, 3, 14, 6)", tres)
        self.assertIn('path="res://art/atlas/atlas.png"', tres)

    def test_csv_output(self):
        sprites = load_all([("a", make_image((30, 20), (1, 2, 3, 255)))])
        result = pack_sprites(sprites, BASE)
        out = Path(tempfile.mkdtemp())
        written = write_outputs(result, sprites, out, "csv")
        self.assertIn("atlas.csv", written)
        rows = (out / "atlas.csv").read_text(encoding="utf-8").strip().splitlines()
        self.assertTrue(rows[0].startswith("name,page,x,y,w,h"))
        self.assertTrue(rows[1].startswith("a,0,"))

    def test_existing_files_get_suffix(self):
        sprites = load_all([("a", make_image((30, 20), (1, 2, 3, 255)))])
        result = pack_sprites(sprites, BASE)
        out = Path(tempfile.mkdtemp())
        (out / "atlas.png").write_bytes(b"old")
        written = write_outputs(result, sprites, out, "json")
        self.assertIn("atlas_2.png", written)
        self.assertEqual((out / "atlas.png").read_bytes(), b"old")


class StringsAndServerTests(unittest.TestCase):
    def _strings_keys(self):
        text = (Path(__file__).resolve().parents[1] / "src" / "spriteatlas" / "web" / "strings.js").read_text(encoding="utf-8")
        import re

        en_block = text.split("en: {", 1)[1].split("\n  },", 1)[0]
        ru_block = text.split("ru: {", 1)[1].split("\n  },", 1)[0]
        keys = lambda block: re.findall(r"^\s{4}(\w+):", block, re.M)
        values = lambda block: re.findall(r'^\s{4}\w+: "(.*)",?$', block, re.M)
        return keys(en_block), keys(ru_block), values(en_block), values(ru_block)

    def test_strings_parity(self):
        en_keys, ru_keys, en_values, ru_values = self._strings_keys()
        self.assertEqual(sorted(en_keys), sorted(ru_keys))
        self.assertGreater(len(en_keys), 20)
        for value in en_values + ru_values:
            self.assertTrue(value.strip())

    def test_page_sizes_are_powers_of_two(self):
        for size in PAGE_SIZES:
            self.assertEqual(size & (size - 1), 0)

    def test_server_without_token_is_403(self):
        import threading
        import urllib.error
        import urllib.request

        from spriteatlas import shell

        web = Path(__file__).resolve().parents[1] / "src" / "spriteatlas" / "web"
        server = shell.make_server(web, {"ping": lambda body: {}}, "test-token")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/api/state"
            request = urllib.request.Request(
                url, data=b"{}", headers={"Content-Type": "application/json"}, method="POST"
            )
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request, timeout=5)
            self.assertEqual(caught.exception.code, 403)
        finally:
            server.shutdown()


if __name__ == "__main__":
    unittest.main()
