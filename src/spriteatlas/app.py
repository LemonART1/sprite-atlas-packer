# -*- coding: utf-8 -*-
"""Atlas Packer server: state, packing jobs and file dialogs."""
from __future__ import annotations

import argparse
import secrets
import tempfile
import threading
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import shell
from .core import (
    PAGE_SIZES,
    SpriteIn,
    collect_files,
    collect_folder,
    load_sprite,
    pack_sprites,
    render_pages,
    unique_names,
    write_outputs,
)

APP_TITLE = "Atlas Packer"
DEFAULT_SETTINGS = {
    "page_size": 512,
    "padding": 4,
    "extrude": 1,
    "trim": True,
    "rotate": True,
    "pow2_only": True,
    "format": "json",
    "godot_path": "res://art/atlas/",
}


class AppState:
    def __init__(self) -> None:
        self.settings = dict(DEFAULT_SETTINGS)
        self.sprites: list[SpriteIn] = []
        self.result = None
        self.folder_label = ""
        self.work_dir = Path(tempfile.mkdtemp(prefix="atlas-packer-"))
        self.media: dict[str, Path] = {}
        self.revision = 0
        self.job = {"running": False, "progress": 0, "error_code": "", "done": True}
        self.lock = threading.Lock()

    # -- packing and previews -------------------------------------------------
    def repack_locked(self) -> None:
        self.result = pack_sprites(self.sprites, self.settings)
        self.media = {}
        ok_sprites = [s for s in self.sprites if s.status == "ok" and s.image is not None]
        for index, sprite in enumerate(ok_sprites):
            thumb = sprite.image.copy()
            thumb.thumbnail((96, 96))
            path = self.work_dir / f"thumb_{index}.png"
            thumb.save(path)
            self.media[f"thumb{index}"] = path
        if self.result is not None:
            for index, image in enumerate(render_pages(self.result)):
                path = self.work_dir / f"page_{index}.png"
                image.save(path)
                self.media[f"page{index}"] = path
        self.revision += 1

    def state_payload(self) -> dict:
        too_large = set(self.result.too_large) if self.result else set()
        ok_index = {}
        index = 0
        for sprite in self.sprites:
            if sprite.status == "ok":
                ok_index[sprite.name] = index
                index += 1
        sprites = []
        for sprite in self.sprites:
            sprites.append(
                {
                    "name": sprite.name,
                    "width": sprite.width,
                    "height": sprite.height,
                    "status": sprite.status,
                    "error_code": sprite.error_code,
                    "too_large": sprite.name in too_large,
                    "thumb": f"thumb{ok_index[sprite.name]}" if sprite.name in ok_index else "",
                }
            )
        placed_names = 0
        pages = []
        if self.result is not None:
            for page_index, page in enumerate(self.result.pages):
                rects = []
                for placed in page:
                    placed_names += len(placed.names)
                    for name in placed.names:
                        rects.append(
                            {
                                "name": name,
                                "x": placed.x,
                                "y": placed.y,
                                "w": placed.w,
                                "h": placed.h,
                                "page": page_index,
                            }
                        )
                pages.append(
                    {
                        "media": f"page{page_index}",
                        "width": self.result.page_sizes[page_index][0],
                        "height": self.result.page_sizes[page_index][1],
                        "rects": rects,
                    }
                )
        return {
            "sprites": sprites,
            "settings": self.settings,
            "folder": self.folder_label,
            "revision": self.revision,
            "stats": {
                "sprites": placed_names,
                "unique": len(self.result.pages) and sum(len(p) for p in self.result.pages) or 0,
                "pages": len(pages),
                "fill": self.result.fill_percent if self.result else 0,
                "page_sizes": [f"{w}x{h}" for w, h in (self.result.page_sizes if self.result else [])],
            },
            "pages": pages,
            "page_sizes": list(PAGE_SIZES),
        }

    # -- jobs ------------------------------------------------------------------
    def _run_job(self, fn) -> None:
        with self.lock:
            if self.job["running"]:
                raise ValueError("job_busy")
            self.job = {"running": True, "progress": 0, "error_code": "", "done": False}

        def target() -> None:
            try:
                fn(self.job)
                with self.lock:
                    self.job.update({"running": False, "done": True, "progress": 100})
            except ValueError as error:
                with self.lock:
                    self.job.update({"running": False, "done": True, "error_code": str(error)})
            except Exception:
                with self.lock:
                    self.job.update({"running": False, "done": True, "error_code": "job_failed"})

        threading.Thread(target=target, daemon=True).start()

    def start_load(self, named_paths, settings: dict, label: str) -> None:
        def work(job) -> None:
            with self.lock:
                self.settings = {**self.settings, **settings}
                self.folder_label = label
                self.sprites = []
            total = max(1, len(named_paths))
            loaded = []
            for index, (name, path) in enumerate(named_paths):
                loaded.append(load_sprite(name, path))
                job["progress"] = int(100 * (index + 1) / total)
            with self.lock:
                self.sprites = loaded
                self.repack_locked()

        self._run_job(work)

    def start_repack(self, settings: dict) -> None:
        def work(job) -> None:
            job["progress"] = 40
            with self.lock:
                self.settings = {**self.settings, **settings}
                self.repack_locked()
                job["progress"] = 100

        self._run_job(work)


def _clean_settings(raw: dict, current: dict) -> dict:
    settings = dict(current)
    if raw.get("page_size") in PAGE_SIZES:
        settings["page_size"] = int(raw["page_size"])
    for key, low, high in (("padding", 0, 16), ("extrude", 0, 4)):
        if key in raw:
            try:
                settings[key] = max(low, min(high, int(raw[key])))
            except (TypeError, ValueError):
                pass
    for key in ("trim", "rotate", "pow2_only"):
        if key in raw:
            settings[key] = bool(raw[key])
    if raw.get("format") in ("json", "godot", "csv"):
        settings["format"] = raw["format"]
    if isinstance(raw.get("godot_path"), str) and raw["godot_path"].strip():
        settings["godot_path"] = raw["godot_path"].strip()
    return settings


def build_handlers(state: AppState) -> dict:
    def get_state(body: dict) -> dict:
        with state.lock:
            return state.state_payload()

    def job_status(body: dict) -> dict:
        with state.lock:
            return dict(state.job)

    def pick_folder(body: dict) -> dict:
        return {"path": shell.pick_folder(str(body.get("title") or "Folder"))}

    def pick_files(body: dict) -> dict:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            paths = filedialog.askopenfilenames(
                title=str(body.get("title") or "Images"),
                parent=root,
                filetypes=[
                    ("Images", "*.png *.webp *.bmp"),
                    ("All files", "*.*"),
                ],
            )
        finally:
            root.destroy()
        return {"paths": [str(p) for p in paths]}

    def load_folder(body: dict) -> dict:
        raw_path = str(body.get("path") or "")
        root = Path(raw_path)
        if not root.is_dir():
            raise ValueError("folder_not_found")
        settings = _clean_settings(body.get("settings") or {}, state.settings)
        named = unique_names(collect_folder(root))
        if not named:
            raise ValueError("no_sprites")
        state.start_load(named, settings, root.name)
        return {}

    def load_files(body: dict) -> dict:
        paths = [Path(str(p)) for p in body.get("paths") or []]
        settings = _clean_settings(body.get("settings") or {}, state.settings)
        named = unique_names(collect_files(paths))
        if not named:
            raise ValueError("no_sprites")
        state.start_load(named, settings, "")
        return {}

    def repack(body: dict) -> dict:
        settings = _clean_settings(body.get("settings") or {}, state.settings)
        with state.lock:
            if not state.sprites:
                raise ValueError("no_sprites")
        state.start_repack(settings)
        return {}

    def save(body: dict) -> dict:
        out_dir = Path(str(body.get("path") or ""))
        if not out_dir.is_dir():
            raise ValueError("folder_not_found")
        with state.lock:
            settings = _clean_settings(body.get("settings") or {}, state.settings)
            state.settings = settings
            result = pack_sprites(state.sprites, settings)
            state.result = result
            sprites = list(state.sprites)
        fmt = settings["format"]
        rotate_note = ""
        if fmt == "godot" and settings.get("rotate"):
            rotate_note = "godot_no_rotate"
        try:
            files = write_outputs(result, sprites, out_dir, fmt, settings["godot_path"])
        except ValueError:
            raise
        except OSError:
            raise ValueError("output_failed")
        return {"files": files, "rotate_note": rotate_note}

    def media(body: dict) -> dict:
        media_id = str(body.get("id") or "")
        path = state.media.get(media_id)
        if path is None:
            raise ValueError("media_not_found")
        return {"path": str(path)}

    return {
        "state": get_state,
        "job": job_status,
        "pick_folder": pick_folder,
        "pick_files": pick_files,
        "load_folder": load_folder,
        "load_files": load_files,
        "repack": repack,
        "save": save,
        "media": media,
    }


def make_demo_sprites(base: Path) -> Path:
    folder = base / "demo-sprites"
    icons = folder / "icons"
    icons.mkdir(parents=True, exist_ok=True)
    colors = [
        (255, 90, 90), (255, 170, 60), (250, 220, 80), (120, 220, 120),
        (80, 190, 255), (150, 130, 255), (255, 120, 200), (240, 240, 240),
    ]
    font = ImageFont.load_default(size=28) if hasattr(ImageFont, "load_default") else ImageFont.load_default()
    sizes = [
        (180, 120), (96, 96), (140, 70), (64, 48), (120, 160),
        (48, 48), (200, 60), (80, 140), (56, 56), (160, 90),
        (72, 110), (110, 110), (40, 90), (150, 150), (88, 44),
        (130, 80), (66, 66), (190, 140), (52, 120), (100, 100),
    ]

    def framed(index: int, w: int, h: int, pad: int) -> Image.Image:
        img = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        color = colors[index % len(colors)] + (255,)
        kind = index % 4
        x0, y0, x1, y1 = pad + 3, pad + 3, pad + w - 4, pad + h - 4
        if kind == 0:
            draw.rounded_rectangle([x0, y0, x1, y1], radius=min(14, w // 4), fill=color)
            draw.ellipse([x0 + w // 4, y0 + h // 4, x1 - w // 4, y1 - h // 4], fill=(20, 20, 30, 255))
        elif kind == 1:
            draw.ellipse([x0, y0, x1, y1], fill=color)
            draw.regular_polygon(( (x0 + x1) // 2, (y0 + y1) // 2, min(w, h) // 4), 5, fill=(20, 20, 30, 255))
        elif kind == 2:
            points = [(x0, y1), ((x0 + x1) // 2, y0), (x1, y1)]
            draw.polygon(points, fill=color)
            draw.rectangle([x0 + w // 3, y0 + h // 2, x1 - w // 3, y1 - h // 4], fill=(20, 20, 30, 255))
        else:
            for row in range(0, h, 16):
                for col in range(0, w, 16):
                    if (row // 16 + col // 16 + index) % 2 == 0:
                        draw.rectangle([pad + col + 2, pad + row + 2, pad + col + 13, pad + row + 13], fill=color)
            draw.text((pad + 6, pad + 4), chr(65 + index % 26), font=font, fill=(20, 20, 30, 255))
        return img

    for index, (w, h) in enumerate(sizes):
        pad = 12 if index % 3 == 0 else 2
        image = framed(index, w, h, pad)
        target_dir = icons if index % 5 == 4 else folder
        image.save(target_dir / f"sprite_{index + 1:02d}.png")
    # One exact duplicate pair and two smaller close-ups for nearer looks.
    framed(3, 96, 96, 2).save(folder / "sprite_copy.png")
    framed(7, 150, 100, 14).save(icons / "sprite_wide.png")
    framed(11, 90, 150, 10).save(icons / "sprite_tall.png")
    framed(15, 120, 120, 0).save(folder / "sprite_square.png")
    return folder


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="spriteatlas")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--serve-only", action="store_true")
    parser.add_argument("folder", nargs="?", default="")
    args = parser.parse_args(argv)

    state = AppState()
    handlers = build_handlers(state)

    if args.demo:
        demo_folder = make_demo_sprites(state.work_dir)
        named = unique_names(collect_folder(demo_folder))
        state.start_load(named, dict(DEFAULT_SETTINGS), "demo-sprites")
        # Demo must be ready when the first screen is drawn.
        import time

        for _ in range(200):
            if state.job.get("done"):
                break
            time.sleep(0.05)
    elif args.folder:
        root = Path(args.folder)
        if root.is_dir():
            named = unique_names(collect_folder(root))
            state.start_load(named, dict(DEFAULT_SETTINGS), root.name)
            import time

            for _ in range(200):
                if state.job.get("done"):
                    break
                time.sleep(0.05)

    web_dir = Path(__file__).resolve().parent / "web"
    if args.serve_only:
        import os
        import secrets as _secrets
        import threading

        settings_path = Path(os.environ.get("LOCALAPPDATA", ".")) / APP_TITLE / "lang.txt"
        full_handlers = {"lang": shell.language_handler(settings_path), **handlers}
        token = _secrets.token_urlsafe(24)
        server = shell.make_server(web_dir, full_handlers, token)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"http://127.0.0.1:{server.server_port}/?t={token}", flush=True)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
        finally:
            server.shutdown()
    else:
        shell.run(web_dir, handlers, title=APP_TITLE)


if __name__ == "__main__":
    main()
