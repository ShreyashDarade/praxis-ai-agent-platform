"""Assembles desktop/runtime/: the private Python runtime the Praxis exe starts its core with.

    python desktop/build_runtime.py [--venv PATH]

Copies the base CPython install (interpreter, DLLs, standard library), the virtualenv's
site-packages (every dependency, including the embedded PostgreSQL), and the Praxis package
(with the built console and launch page) into runtime/. Tauri bundles that folder next to
the exe, so the installed app needs no Python, Java or database on the machine.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
OUT = ROOT / "runtime"

SKIP_STDLIB = {"test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3",
               "site-packages", "__pycache__", "venv"}
SKIP_ANYWHERE = shutil.ignore_patterns("__pycache__", "*.pyc", "tests", "test")
# A rebuild keeps the previous bytecode only for files that did not change (compileall checks).


def venv_paths(venv: Path) -> tuple[Path, Path]:
    python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    out = subprocess.check_output([str(python), "-c",
                                   "import sys, site; print(sys.base_prefix); print(site.getsitepackages()[-1])"],
                                  text=True).split("\n")
    return Path(out[0].strip()), Path(out[1].strip())


def copy_base(base: Path) -> None:
    for item in base.iterdir():
        if item.is_file() and item.suffix.lower() in (".exe", ".dll", ".zip", ".pth", ".txt"):
            shutil.copy2(item, OUT / item.name)
    if (base / "DLLs").is_dir():
        shutil.copytree(base / "DLLs", OUT / "DLLs", dirs_exist_ok=True)
    lib = OUT / "Lib"
    lib.mkdir(parents=True, exist_ok=True)
    for item in (base / "Lib").iterdir():
        if item.name in SKIP_STDLIB:
            continue
        if item.is_dir():
            shutil.copytree(item, lib / item.name, dirs_exist_ok=True, ignore=SKIP_ANYWHERE)
        else:
            shutil.copy2(item, lib / item.name)


def copy_site_packages(site: Path) -> None:
    dest = OUT / "Lib" / "site-packages"
    shutil.copytree(site, dest, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "pip", "pip-*",
                                                  "praxis*.pth", "__editable__*"))


def copy_praxis() -> None:
    web = REPO / "praxis" / "web" / "console" / "index.html"
    if not web.is_file():
        raise SystemExit("build the console first: cd frontend && npm run build")
    dest = OUT / "app" / "praxis"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(REPO / "praxis", dest, ignore=SKIP_ANYWHERE)


MODELS = ("models--sentence-transformers--all-MiniLM-L6-v2",)  # the knowledge embedder


def copy_models() -> None:
    """Bundles the embedding model so a fresh install works offline (symlinks resolved)."""
    hub = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub"
    for name in MODELS:
        src = hub / name
        if not src.is_dir():
            print(f"warning: {name} is not in {hub}; the app will download it on first use")
            continue
        dest = OUT / "hf" / "hub" / name
        # snapshots/ holds the files (symlinks resolved); blobs/ would duplicate them.
        for part in ("refs", "snapshots"):
            if (src / part).is_dir():
                shutil.copytree(src / part, dest / part, symlinks=False, dirs_exist_ok=True)


def trim() -> None:
    """Keeps the installer under NSIS's 2 GB limit: drops what nothing needs at run time.

    Bytecode is not shipped; the installer compiles it on the user's machine
    (src-tauri/windows/hooks.nsh), so the first start is still fast."""
    for cache in list(OUT.rglob("__pycache__")):
        shutil.rmtree(cache, ignore_errors=True)
    site = OUT / "Lib" / "site-packages"
    shutil.rmtree(site / "torch" / "include", ignore_errors=True)  # C++ headers
    for pattern in ("*.lib", "*.pdb"):  # import libraries and debug symbols
        for f in site.rglob(pattern):
            f.unlink(missing_ok=True)


PACK = ROOT / "runtime-pack" / "runtime.zip"


def pack() -> None:
    """One archive instead of ~80,000 files: the build copies one file, NSIS stays under its
    2 GB limit, and the installer unpacks it with Windows' own tar (src-tauri/windows/hooks.nsh)."""
    import zipfile

    PACK.parent.mkdir(exist_ok=True)
    tmp = PACK.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for path in sorted(OUT.rglob("*")):
            if path.is_file():
                z.write(path, Path("runtime") / path.relative_to(OUT))
    tmp.replace(PACK)
    print(f"packed: {PACK} ({PACK.stat().st_size / 1e9:.2f} GB)")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--venv", required=True, help="virtualenv with every Praxis dependency")
    args = parser.parse_args()
    base, site = venv_paths(Path(args.venv))
    OUT.mkdir(exist_ok=True)
    print(f"base python: {base}\nsite-packages: {site}")
    copy_base(base)
    copy_site_packages(site)
    copy_praxis()
    copy_models()
    trim()
    pack()
    size = sum(f.stat().st_size for f in OUT.rglob("*") if f.is_file())
    print(f"runtime ready: {OUT} ({size / 1e9:.2f} GB)")


if __name__ == "__main__":
    main()
