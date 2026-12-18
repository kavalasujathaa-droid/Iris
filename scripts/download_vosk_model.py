"""Download lightweight Vosk offline STT models for IRIS."""

from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path
import httpx

MODELS = {
    "en-in": ("vosk-model-small-en-in-0.4", "https://alphacephei.com/vosk/models/vosk-model-small-en-in-0.4.zip"),
    "en-us": ("vosk-model-small-en-us-0.15", "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"),
    "hi": ("vosk-model-small-hi-0.22", "https://alphacephei.com/vosk/models/vosk-model-small-hi-0.22.zip"),
    "te": ("vosk-model-small-te-0.42", "https://alphacephei.com/vosk/models/vosk-model-small-te-0.42.zip"),
}


def download_model(lang_key: str, dest_root: Path) -> Path:
    if lang_key not in MODELS:
        raise ValueError(f"Unknown model key '{lang_key}'. Choose from: {', '.join(MODELS)}")
    folder_name, url = MODELS[lang_key]
    target = dest_root / folder_name
    if target.is_dir() and (target / "am").is_dir():
        print(f"Already present: {target}")
        return target
    dest_root.mkdir(parents=True, exist_ok=True)
    zip_path = dest_root / f"{folder_name}.zip"
    print(f"Downloading {url} -> {zip_path} ...")
    with httpx.stream("GET", url, follow_redirects=True, timeout=180.0) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("content-length", 0))
        done = 0
        with zip_path.open("wb") as fh:
            for chunk in resp.iter_bytes(131072):
                fh.write(chunk)
                done += len(chunk)
    print(f"Downloaded {done / 1048576:.1f} MB (expected {total / 1048576:.1f} MB). Extracting...")
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(dest_root)
    zip_path.unlink(missing_ok=True)
    if not target.is_dir():
        # Handle any unexpected nested layout
        for child in dest_root.iterdir():
            if child.is_dir() and folder_name in child.name:
                target = child
                break
    print(f"Ready: {target}")
    return target


if __name__ == "__main__":
    keys = sys.argv[1:] or ["en-in"]
    root = Path(__file__).resolve().parent.parent / "assets" / "iris" / "models"
    for k in keys:
        download_model(k, root)
