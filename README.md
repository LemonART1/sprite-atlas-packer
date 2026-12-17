[Русская версия](README.ru.md)

# Atlas Packer

Atlas Packer packs a folder of pictures into one or more texture atlas pages and writes PNG plus a description your engine understands. It runs locally, your source files are only read, never moved or changed.

![Atlas Packer main window](docs/screenshot.png)

## Run

Download the archive from the releases page, unpack it and run `AtlasPacker.exe`. Add a folder with PNG, WebP or BMP pictures (or individual files), adjust the settings and press "Save atlas". The window opens in English, the `EN / RU` switcher in the sidebar switches the language immediately.

From source, with Python 3.11 or newer:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
$env:PYTHONPATH = "src"
.venv\Scripts\python -m spriteatlas
```

Useful flags: `--demo` opens the window with generated demo sprites, `--serve-only` prints the local address and serves without a window, a folder path as an argument loads that folder on start.

## Settings

- Max page size: 256, 512, 1024, 2048, 4096 or 8192 px.
- Padding between sprites, 0 to 16 px.
- Edge extrude, 0 to 4 px: the outermost pixel rows are copied outward so scaled sprites do not show seams.
- Trim transparent edges, with the offsets kept in the description.
- Allow 90 degree rotation.
- Power of two page size only: pages keep the selected power of two size instead of being cropped to the used area.
- Identical pictures are packed once and share one frame in the description.
- Sprites that do not fit create more pages instead of an error. A sprite larger than a page is reported in the list and skipped.

Packing uses MaxRects with several sort orders (height, area, long side) and two heuristics (best short side fit, best area fit). The best result wins: fewest pages, then most used area. The result is deterministic: the same input always produces the same atlas.

Hovering a sprite in the preview shows its name, size and position. The numbers on top show sprite count, atlas size, fill percent and page count.

## Output formats

You pick the output folder. Existing files are never overwritten silently: a `_2`, `_3` suffix is added to the whole set instead. Files are written to a temporary name next to the target and moved into place, so a failure midway does not leave half written results.

- **PNG + JSON (hash)**, understood by Phaser and PixiJS. One page: `atlas.png` and `atlas.json`. Several pages: `atlas_0.png` with `atlas_0.json`, `atlas_1.png` with `atlas_1.json` and so on, each JSON describes only its own page and its `meta.image` points to that PNG. Frames contain `frame {x, y, w, h}`, `rotated`, `trimmed`, `spriteSourceSize` and `sourceSize`.
- **Godot 4**: one `.tres` file per sprite name next to the atlas PNG. Each file is an `AtlasTexture` with `atlas`, `region` and `margin` for trimmed sprites. Set the project path, for example `res://art/atlas/`, in the settings. AtlasTexture cannot rotate, so rotation is switched off automatically for this format.
- **CSV**: one `atlas.csv` with columns `name, page, x, y, w, h, rotated, offset_x, offset_y, source_w, source_h` (page is 0-based), plus the atlas PNGs. For custom engines.

## What it cannot do

- No animation packing: every input picture is one static frame.
- No texture compression and no mipmaps, the output is a plain PNG.
- No Unity sprite atlas format.
- No manual editing of placements: if you do not like a layout, change the settings and repack.

## Build

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1
```

The script creates a virtual environment, builds `dist\AtlasPacker\AtlasPacker.exe` with PyInstaller and packs `dist\AtlasPacker-v1.0-win64.zip` with `LICENSE`, `THIRD_PARTY.md` and the license texts of the bundled libraries inside.

## Tests

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```
