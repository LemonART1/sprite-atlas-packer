# -*- coding: utf-8 -*-
"""Sprites loading, MaxRects packing and atlas writers. No UI here."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

SUPPORTED_EXTENSIONS = {".png", ".webp", ".bmp"}
PAGE_SIZES = (256, 512, 1024, 2048, 4096, 8192)


@dataclass
class SpriteIn:
    """One source file. Status is ok, error or unsupported."""

    name: str
    path: Path
    status: str = "ok"
    error_code: str = ""
    image: Image.Image | None = None  # full RGBA image as loaded

    @property
    def width(self) -> int:
        return self.image.width if self.image is not None else 0

    @property
    def height(self) -> int:
        return self.image.height if self.image is not None else 0


def _is_link(path: Path) -> bool:
    return path.is_symlink()


def collect_folder(root: Path) -> list[tuple[str, Path]]:
    """Files under root as relative names without extension. Links are not followed."""
    root = root.resolve()
    found: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames if not _is_link(base / d)
        )
        for filename in sorted(filenames):
            path = base / filename
            if _is_link(path):
                continue
            rel = path.relative_to(root)
            name = rel.with_suffix("").as_posix()
            found.append((name, path))
    found.sort(key=lambda item: item[0])
    return found


def collect_files(paths: list[Path]) -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    for path in paths:
        if path.is_dir() and not _is_link(path):
            out.extend(collect_folder(path))
        elif path.is_file() and not _is_link(path):
            out.append((path.with_suffix("").name, path))
    return out


def unique_names(named_paths: list[tuple[str, Path]]) -> list[tuple[str, Path]]:
    seen: dict[str, int] = {}
    out = []
    for name, path in named_paths:
        count = seen.get(name, 0) + 1
        seen[name] = count
        out.append((name if count == 1 else f"{name}_{count}", path))
    return out


def load_sprite(name: str, path: Path) -> SpriteIn:
    sprite = SpriteIn(name=name, path=path)
    if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        sprite.status = "unsupported"
        sprite.error_code = "unsupported_format"
        return sprite
    try:
        with Image.open(path) as opened:
            opened.load()
            sprite.image = opened.convert("RGBA")
    except Exception:
        sprite.status = "error"
        sprite.error_code = "broken_image"
    return sprite


def trim_info(image: Image.Image, trim: bool) -> tuple[Image.Image, int, int]:
    """Return (effective image, offset_x, offset_y). Fully transparent stays whole."""
    if not trim:
        return image, 0, 0
    bbox = image.getbbox()
    if bbox is None or bbox == (0, 0, image.width, image.height):
        return image, 0, 0
    return image.crop(bbox), bbox[0], bbox[1]


@dataclass
class PackedSprite:
    """One unique picture placed on a page. Several names may share it."""

    digest: str
    page: int
    x: int  # frame position in the atlas, extrude margin excluded
    y: int
    w: int  # frame size in the atlas, swapped when rotated
    h: int
    rotated: bool
    eff_w: int  # trimmed size before rotation
    eff_h: int
    names: list[str] = field(default_factory=list)


@dataclass
class PackResult:
    pages: list[list[PackedSprite]]
    page_sizes: list[tuple[int, int]]  # canvas size per page
    too_large: list[str]  # sprite names that did not fit an empty page
    fill_percent: float
    settings: dict


@dataclass
class _Item:
    digest: str
    eff_w: int
    eff_h: int
    names: list[str]


class _Rect:
    __slots__ = ("x", "y", "w", "h")

    def __init__(self, x: int, y: int, w: int, h: int):
        self.x, self.y, self.w, self.h = x, y, w, h

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h


def _split_free(free: _Rect, used: _Rect) -> list[_Rect]:
    out = []
    if used.x > free.x:
        out.append(_Rect(free.x, free.y, used.x - free.x, free.h))
    if used.right < free.right:
        out.append(_Rect(used.right, free.y, free.right - used.right, free.h))
    if used.y > free.y:
        out.append(_Rect(free.x, free.y, free.w, used.y - free.y))
    if used.bottom < free.bottom:
        out.append(_Rect(free.x, used.bottom, free.w, free.bottom - used.bottom))
    return [r for r in out if r.w > 0 and r.h > 0]


def _prune(free_rects: list[_Rect]) -> list[_Rect]:
    out: list[_Rect] = []
    for rect in free_rects:
        contained = False
        kept = []
        for other in out:
            if (
                rect.x >= other.x
                and rect.y >= other.y
                and rect.right <= other.right
                and rect.bottom <= other.bottom
            ):
                contained = True
                break
            if not (
                other.x >= rect.x
                and other.y >= rect.y
                and other.right <= rect.right
                and other.bottom <= rect.bottom
            ):
                kept.append(other)
        if not contained:
            kept.append(rect)
            out = kept
    return out


def _place(free_rects: list[_Rect], used: _Rect) -> list[_Rect]:
    result: list[_Rect] = []
    for free in free_rects:
        if (
            used.x < free.right
            and used.right > free.x
            and used.y < free.bottom
            and used.bottom > free.y
        ):
            result.extend(_split_free(free, used))
        else:
            result.append(free)
    return _prune(result)


def _score(free: _Rect, w: int, h: int, heuristic: str) -> tuple:
    if heuristic == "area":
        return (free.w * free.h - w * h, free.y, free.x)
    return (min(free.w - w, free.h - h), free.y, free.x)  # short side fit


def _attempt(
    items: list[_Item],
    page_size: int,
    padding: int,
    extrude: int,
    allow_rotate: bool,
    heuristic: str,
) -> list[list[PackedSprite]] | None:
    pages_free: list[list[_Rect]] = [[_Rect(0, 0, page_size, page_size)]]
    pages: list[list[PackedSprite]] = [[]]
    for item in items:
        variants = [(item.eff_w, item.eff_h, False)]
        if allow_rotate and item.eff_w != item.eff_h:
            variants.append((item.eff_h, item.eff_w, True))
        best = None  # (score, page, x, y, w, h, rotated)
        for page_index, free_rects in enumerate(pages_free):
            for free in free_rects:
                for eff_w, eff_h, rotated in variants:
                    pw = eff_w + 2 * extrude + padding
                    ph = eff_h + 2 * extrude + padding
                    if pw <= free.w and ph <= free.h:
                        score = _score(free, pw, ph, heuristic)
                        candidate = (score, page_index, free.x, free.y, pw, ph, rotated, eff_w, eff_h)
                        if best is None or candidate < best:
                            best = candidate
        if best is None:
            pages_free.append([_Rect(0, 0, page_size, page_size)])
            pages.append([])
            page_index = len(pages_free) - 1
            for eff_w, eff_h, rotated in variants:
                pw = eff_w + 2 * extrude + padding
                ph = eff_h + 2 * extrude + padding
                if pw <= page_size and ph <= page_size:
                    best = ((0, 0, 0), page_index, 0, 0, pw, ph, rotated, eff_w, eff_h)
                    break
            if best is None:
                return None
        _, page_index, x, y, pw, ph, rotated, eff_w, eff_h = best
        pages_free[page_index] = _place(pages_free[page_index], _Rect(x, y, pw, ph))
        pages[page_index].append(
            PackedSprite(
                digest=item.digest,
                page=page_index,
                x=x + extrude,
                y=y + extrude,
                w=eff_w,
                h=eff_h,
                rotated=rotated,
                eff_w=item.eff_w,
                eff_h=item.eff_h,
                names=list(item.names),
            )
        )
    return pages


def expand_edges(image: Image.Image, extrude: int) -> Image.Image:
    """Copy the outermost pixel rows and columns outward by extrude pixels."""
    if extrude <= 0:
        return image
    w, h = image.size
    out = Image.new("RGBA", (w + 2 * extrude, h + 2 * extrude), (0, 0, 0, 0))
    out.paste(image, (extrude, extrude))
    top = image.crop((0, 0, w, 1)).resize((w, extrude), Image.NEAREST)
    bottom = image.crop((0, h - 1, w, h)).resize((w, extrude), Image.NEAREST)
    left = image.crop((0, 0, 1, h)).resize((extrude, h), Image.NEAREST)
    right = image.crop((w - 1, 0, w, h)).resize((extrude, h), Image.NEAREST)
    out.paste(top, (extrude, 0))
    out.paste(bottom, (extrude, h + extrude))
    out.paste(left, (0, extrude))
    out.paste(right, (w + extrude, extrude))
    for corner, at in (
        ((0, 0), (0, 0)),
        ((w - 1, 0), (w + extrude, 0)),
        ((0, h - 1), (0, h + extrude)),
        ((w - 1, h - 1), (w + extrude, h + extrude)),
    ):
        pixel = image.crop((corner[0], corner[1], corner[0] + 1, corner[1] + 1))
        out.paste(pixel.resize((extrude, extrude), Image.NEAREST), at)
    return out


def pack_sprites(sprites: list[SpriteIn], settings: dict) -> PackResult:
    """Pack loaded sprites. Returns pages, too-large names and fill percent."""
    page_size = int(settings["page_size"])
    padding = int(settings["padding"])
    extrude = int(settings["extrude"])
    trim = bool(settings["trim"])
    allow_rotate = bool(settings["rotate"]) and settings.get("format") != "godot"
    pow2_only = bool(settings.get("pow2_only", True))

    # Group identical trimmed pictures: they are placed once.
    groups: dict[str, _Item] = {}
    info: dict[str, tuple[Image.Image, int, int, SpriteIn]] = {}
    too_large: list[str] = []
    for sprite in sprites:
        if sprite.status != "ok" or sprite.image is None:
            continue
        eff, off_x, off_y = trim_info(sprite.image, trim)
        digest = hashlib.sha256(
            f"{eff.width}x{eff.height}:".encode() + eff.tobytes()
        ).hexdigest()
        fits_w = eff.width + 2 * extrude + padding <= page_size
        fits_h = eff.height + 2 * extrude + padding <= page_size
        fits_rot = (
            eff.height + 2 * extrude + padding <= page_size
            and eff.width + 2 * extrude + padding <= page_size
        )
        if not ((fits_w and fits_h) or (allow_rotate and fits_rot)):
            too_large.append(sprite.name)
            continue
        if digest not in groups:
            groups[digest] = _Item(digest, eff.width, eff.height, [])
            info[digest] = (eff, off_x, off_y, sprite)
        groups[digest].names.append(sprite.name)

    items = list(groups.values())

    def by_height(item: _Item):
        return (-item.eff_h, -item.eff_w, item.names[0])

    def by_area(item: _Item):
        return (-(item.eff_w * item.eff_h), -item.eff_h, item.names[0])

    def by_long_side(item: _Item):
        return (-max(item.eff_w, item.eff_h), -item.eff_h, item.names[0])

    attempts = []
    for sorter in (by_height, by_area, by_long_side):
        for heuristic in ("short", "area"):
            ordered = sorted(items, key=sorter)
            pages = _attempt(ordered, page_size, padding, extrude, allow_rotate, heuristic)
            if pages is None:
                continue
            used = sum(p.w * p.h for page in pages for p in page)
            attempts.append((len(pages), -used, pages))
    if not attempts:
        attempts = [(0, 0, [])]
    attempts.sort(key=lambda entry: (entry[0], entry[1]))
    pages = attempts[0][2]

    used_area = sum(p.w * p.h for page in pages for p in page)
    page_sizes: list[tuple[int, int]] = []
    for page in pages:
        if pow2_only or not page:
            page_sizes.append((page_size, page_size))
        else:
            width = max((p.x + p.w + extrude for p in page), default=page_size)
            height = max((p.y + p.h + extrude for p in page), default=page_size)
            page_sizes.append((min(width, page_size), min(height, page_size)))
    total_area = sum(w * h for w, h in page_sizes) or 1
    result = PackResult(
        pages=pages,
        page_sizes=page_sizes,
        too_large=too_large,
        fill_percent=round(100.0 * used_area / total_area, 1),
        settings=dict(settings),
    )
    result._info = info  # type: ignore[attr-defined]
    return result


def render_pages(result: PackResult) -> list[Image.Image]:
    """Draw atlas page images from a pack result."""
    info = result._info  # type: ignore[attr-defined]
    extrude = int(result.settings["extrude"])
    images: list[Image.Image] = []
    for page, (page_w, page_h) in zip(result.pages, result.page_sizes):
        canvas = Image.new("RGBA", (page_w, page_h), (0, 0, 0, 0))
        for placed in page:
            eff = info[placed.digest][0]
            picture = eff.transpose(Image.Transpose.ROTATE_270) if placed.rotated else eff
            picture = expand_edges(picture, extrude)
            canvas.paste(
                picture,
                (placed.x - extrude, placed.y - extrude),
                picture,
            )
        images.append(canvas)
    return images


def _png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"|?*]', "_", name)
    return cleaned or "sprite"


def _unique_file_set(names: list[str], out_dir: Path) -> dict[str, str]:
    """Map logical file names to final names, suffix _2 and up when taken."""
    suffix = 1
    while True:
        mapping = {}
        clash = False
        for logical in names:
            path = Path(logical)
            final = (
                logical
                if suffix == 1
                else str(path.with_name(f"{path.stem}_{suffix}{path.suffix}"))
            )
            mapping[logical] = final
            if (out_dir / final).exists():
                clash = True
        if not clash:
            return mapping
        suffix += 1


def _write_files_atomically(out_dir: Path, files: dict[str, bytes]) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    mapping = _unique_file_set(list(files), out_dir)
    written: list[str] = []
    for logical, data in files.items():
        final = mapping[logical]
        target = out_dir / final
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp-{secrets.token_hex(4)}")
        tmp.write_bytes(data)
        os.replace(tmp, target)
        written.append(final)
    return written


def _frame_entry(placed: PackedSprite, sprite: SpriteIn, off: tuple[int, int]) -> dict:
    return {
        "frame": {"x": placed.x, "y": placed.y, "w": placed.w, "h": placed.h},
        "rotated": placed.rotated,
        "trimmed": sprite.image is not None
        and (off[0] != 0 or off[1] != 0 or (placed.eff_w, placed.eff_h) != (sprite.width, sprite.height)),
        "spriteSourceSize": {
            "x": off[0],
            "y": off[1],
            "w": placed.eff_w,
            "h": placed.eff_h,
        },
        "sourceSize": {"w": sprite.width, "h": sprite.height},
    }


def write_outputs(
    result: PackResult,
    sprites: list[SpriteIn],
    out_dir: Path,
    fmt: str,
    godot_path: str = "res://art/atlas/",
) -> list[str]:
    """Write atlas files for the chosen format. Returns written file names."""
    info = result._info  # type: ignore[attr-defined]
    by_name = {sprite.name: sprite for sprite in sprites}
    placed_by_name: dict[str, PackedSprite] = {}
    for page in result.pages:
        for placed in page:
            for name in placed.names:
                placed_by_name[name] = placed
    images = render_pages(result)
    files: dict[str, bytes] = {}

    multi = len(images) > 1

    def page_png_name(index: int) -> str:
        return f"atlas_{index}.png" if multi else "atlas.png"

    if fmt == "json":
        for index, page in enumerate(result.pages):
            frames = {}
            for placed in page:
                eff, off_x, off_y, _first = info[placed.digest]
                for name in placed.names:
                    frames[name] = _frame_entry(placed, by_name[name], (off_x, off_y))
            payload = {
                "frames": frames,
                "meta": {
                    "image": page_png_name(index),
                    "size": {"w": result.page_sizes[index][0], "h": result.page_sizes[index][1]},
                    "version": "1.0.0",
                },
            }
            json_name = f"atlas_{index}.json" if multi else "atlas.json"
            files[json_name] = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            files[page_png_name(index)] = _png_bytes(images[index])
    elif fmt == "godot":
        prefix = godot_path if godot_path.endswith("/") else godot_path + "/"
        for index, page in enumerate(result.pages):
            files[page_png_name(index)] = _png_bytes(images[index])
            effs = info
            for placed in page:
                _eff, off_x, off_y, _first = effs[placed.digest]
                for name in placed.names:
                    sprite = by_name[name]
                    margin_w = sprite.width - placed.eff_w
                    margin_h = sprite.height - placed.eff_h
                    tres = (
                        '[gd_resource type="AtlasTexture" format=3]\n\n'
                        f'[ext_resource type="Texture2D" path="{prefix}{page_png_name(index)}" id="1"]\n\n'
                        "[resource]\n"
                        'atlas = ExtResource("1")\n'
                        f"region = Rect2({placed.x}, {placed.y}, {placed.w}, {placed.h})\n"
                        f"margin = Rect2({off_x}, {off_y}, {margin_w}, {margin_h})\n"
                    )
                    parts = Path(name)
                    tres_name = str(
                        parts.with_name(_safe_filename(parts.name) + ".tres")
                    )
                    files[tres_name] = tres.encode("utf-8")
    elif fmt == "csv":
        for index, image in enumerate(images):
            files[page_png_name(index)] = _png_bytes(image)
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(
            ["name", "page", "x", "y", "w", "h", "rotated", "offset_x", "offset_y", "source_w", "source_h"]
        )
        for name in sorted(placed_by_name):
            placed = placed_by_name[name]
            _eff, off_x, off_y, _first = info[placed.digest]
            sprite = by_name[name]
            writer.writerow(
                [
                    name,
                    placed.page,
                    placed.x,
                    placed.y,
                    placed.w,
                    placed.h,
                    "true" if placed.rotated else "false",
                    off_x,
                    off_y,
                    sprite.width,
                    sprite.height,
                ]
            )
        files["atlas.csv"] = buffer.getvalue().encode("utf-8")
    else:
        raise ValueError("bad_format")
    return _write_files_atomically(out_dir, files)
