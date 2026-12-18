# -*- coding: utf-8 -*-
"""Verify the user-supplied original JuCai logo and locked derivatives."""
import os
import sys

os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, OSError, ValueError):
        pass

import hashlib
import json
import argparse
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
MANIFEST_PATH = BASE_DIR / "logo_protection_manifest.json"

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def main() -> int:
    try:
        parser = argparse.ArgumentParser()
        parser.add_argument("--package", type=Path, default=None, help="optional PyInstaller onedir folder")
        args = parser.parse_args()
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        roots = [BASE_DIR] if args.package is None else [args.package, args.package / "_internal"]
        resolved = {}
        for key in ("original_master", "display_asset", "windows_icon"):
            item = manifest[key]
            path = next((root / item["file"] for root in roots if (root / item["file"]).is_file()), None)
            if path is None:
                raise FileNotFoundError(f"Missing protected logo asset: {item['file']}")
            if sha256_file(path).lower() != item["sha256"].lower():
                raise RuntimeError(f"Protected logo hash mismatch: {item['file']}")
            resolved[key] = path

        # Validate the visible PNG against the uploaded original at pixel level.
        from PIL import Image, ImageChops
        with Image.open(resolved["original_master"]) as source:
            source_rgb = source.convert("RGB")
        with Image.open(resolved["display_asset"]) as display:
            display_rgb = display.convert("RGB")
        if source_rgb.size != display_rgb.size:
            raise RuntimeError("Display logo dimensions differ from original master.")
        if ImageChops.difference(source_rgb, display_rgb).getbbox() is not None:
            raise RuntimeError("Display logo pixels differ from original master.")

        print("[OK] Original JuCai logo and all protected assets verified.")
        return 0
    except Exception as exc:
        print(f"[ERROR] Logo verification failed: {exc}", file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
