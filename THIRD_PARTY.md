# Third party components

Atlas Packer uses only Pillow at runtime. Build tools are listed as well
because their license texts ship inside the release archive.

| Component | Version | License |
|---|---|---|
| Pillow | 13.0.0 | MIT (HPND since Pillow 9.2) |
| PyInstaller | 6.22.3 | GPL-2.0-or-later with the PyInstaller license exception |
| pyinstaller-hooks-contrib | see `licenses` folder in the archive | MIT / Apache-2.0 |
| Python | the interpreter used for the build, see `licenses/Python-LICENSE.txt` | PSF License |

Exact versions installed for a build are fixed by `requirements.txt` at the
time of building. License texts of the bundled libraries are copied into the
`licenses` folder of the release archive by `scripts/build.ps1`.
