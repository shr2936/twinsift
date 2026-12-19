"""One-time model download. This is the only code in the project that uses the network.

Files are pinned to a repository revision and verified against a SHA-256.
Run with --all to also fetch the alternatives used by the model comparison.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import urllib.request
from pathlib import Path

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
HUB = "https://huggingface.co"

DINO = "Xenova/dinov2-small/resolve/c2bb04a51fab207c420665f1946016107bffc701/onnx"
CLIP = "Xenova/clip-vit-base-patch32/resolve/6b7c523703ae26e39be4b03774966f8571c7f523/onnx"

DEFAULT = {"dinov2-small-int8.onnx": (f"{DINO}/model_quantized.onnx",
                                    "3afdc8bc63b50558d6e5770f5b799bb82455c2311183a2de43803f343a29d917")}
EXTRAS = {
    "dinov2-small-fp32.onnx": (f"{DINO}/model.onnx",
                               "83141175ec78b4ff9a2bb58a4c7c264ba0054d1c2e122e5a8114b79a8d4179ea"),
    "clip-b32-vision-int8.onnx": (f"{CLIP}/vision_model_quantized.onnx",
                                  "583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299"),
}


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch(name: str, url_path: str, expected: str | None) -> None:
    target = MODELS_DIR / name
    if target.exists() and (expected is None or sha256_of(target) == expected):
        print(f"already present: {name}")
        return
    print(f"downloading {name} ...", flush=True)
    part = target.with_suffix(".part")
    urllib.request.urlretrieve(f"{HUB}/{url_path}", part)
    actual = sha256_of(part)
    if expected and actual != expected:
        part.unlink()
        sys.exit(f"checksum mismatch for {name}: got {actual}")
    part.replace(target)
    print(f"  {target.stat().st_size / 1e6:.1f} MB  sha256={actual}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="also download comparison models")
    args = parser.parse_args()
    MODELS_DIR.mkdir(exist_ok=True)
    wanted = {**DEFAULT, **(EXTRAS if args.all else {})}
    for name, (url_path, digest) in wanted.items():
        fetch(name, url_path, digest)


if __name__ == "__main__":
    main()
