"""Image fingerprints (pixel hash, perceptual hash, embedding) and pair verification."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

cv2.setNumThreads(1)  # parallelism comes from verifying several pairs at once

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp", ".tif", ".tiff"}
MODELS_DIR = Path(__file__).resolve().parent.parent / "models"

# name: (file, mean, std)
MODELS = {
    "dinov2-small-int8": ("dinov2-small-int8.onnx", (0.485, 0.456, 0.406), (0.229, 0.224, 0.225)),
    "dinov2-small-fp32": ("dinov2-small-fp32.onnx", (0.485, 0.456, 0.406), (0.229, 0.224, 0.225)),
    "clip-b32-int8": ("clip-b32-vision-int8.onnx",
                      (0.4815, 0.4578, 0.4082), (0.2686, 0.2613, 0.2758)),
}
DEFAULT_MODEL = "dinov2-small-int8"

WORK_SIDE = 512  # pair verification compares images at this size


def load_rgb(path: str) -> Image.Image:
    """Decode with EXIF orientation applied and transparency flattened onto white."""
    with Image.open(path) as image:
        image = ImageOps.exif_transpose(image)
        if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
            image = image.convert("RGBA")
            background = Image.new("RGBA", image.size, (255, 255, 255, 255))
            image = Image.alpha_composite(background, image)
        return image.convert("RGB")


@dataclass
class ImagePrint:
    width: int
    height: int
    pixel_hash: str
    phash: np.ndarray | None  # 8 x uint64, one per rotation/flip; None for near-blank images
    tensor: np.ndarray | None  # model input, only kept until the embedding is computed


def _orientations(a: np.ndarray) -> list[np.ndarray]:
    """The 8 rotations/mirrorings of an array. Index 0 is the identity, 1-3 are rotations."""
    rotations = [np.rot90(a, k) for k in range(4)]
    return rotations + [np.fliplr(r) for r in rotations]


def _phash(gray32: np.ndarray) -> np.uint64:
    """DCT perceptual hash: which low-frequency coefficients are above their median."""
    low = cv2.dct(np.ascontiguousarray(gray32, dtype=np.float32))[:8, :8].ravel()
    bits = low > np.median(low[1:])
    return np.packbits(bits).view(np.uint64)[0]


def fingerprint(path: str, model: str = DEFAULT_MODEL) -> ImagePrint | None:
    """Fingerprint one image. Returns None for animations and undecodable files."""
    try:
        with Image.open(path) as probe:
            if getattr(probe, "n_frames", 1) > 1:
                return None  # comparing only the first frame could claim false matches
        image = load_rgb(path)
    except Exception:  # corrupt, unsupported or oversized: exact matching still applies
        return None
    pixel_hash = hashlib.sha256(repr(image.size).encode() + image.tobytes()).hexdigest()
    gray = np.asarray(image.convert("L").resize((32, 32), Image.Resampling.BOX), dtype=np.float32)
    phash = None
    if gray.std() >= 4:  # blank pages and solid colours all hash alike
        phash = np.array([_phash(o) for o in _orientations(gray)], dtype=np.uint64)
    _, mean, std = MODELS[model]
    small = np.asarray(image.resize((224, 224), Image.Resampling.BILINEAR), dtype=np.float32)
    tensor = ((small / 255.0 - mean) / std).astype(np.float32).transpose(2, 0, 1)
    return ImagePrint(image.width, image.height, pixel_hash, phash, tensor)


class Embedder:
    """CPU ONNX Runtime wrapper returning unit-length image embeddings."""

    def __init__(self, model: str = DEFAULT_MODEL, threads: int = 4):
        import onnxruntime as ort

        path = MODELS_DIR / MODELS[model][0]
        if not path.exists():
            raise FileNotFoundError(f"Model missing: {path.name}. Run setup.ps1 first.")
        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        self.session = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
        self.input = self.session.get_inputs()[0].name

    def embed(self, tensors: list[np.ndarray]) -> np.ndarray:
        out = self.session.run(None, {self.input: np.stack(tensors)})[0]
        if out.ndim == 3:  # DINOv2: (batch, tokens, dim), token 0 summarises the image
            out = out[:, 0]
        return out / np.linalg.norm(out, axis=1, keepdims=True)


# ---------------------------------------------------------------- pair verification

@dataclass
class Match:
    changed: float  # fraction of the overlapping area that visibly differs
    orientation: int = 0  # 0 as is, 1-3 rotated, 4-7 mirrored
    cropped: bool = False
    shifted: bool = False  # same scale and size but content moved: a re-shoot, not a copy


@lru_cache(maxsize=600)  # about 400 MB at most
def _work_image(path: str, mtime_ns: int) -> np.ndarray:
    image = load_rgb(path)
    image.thumbnail((WORK_SIDE, WORK_SIDE), Image.Resampling.LANCZOS)
    return np.asarray(image)


def _changed_fraction(a: np.ndarray, b: np.ndarray, mask: np.ndarray | None = None) -> float:
    blurred = [cv2.GaussianBlur(x, (5, 5), 1.2).astype(np.int16) for x in (a, b)]
    differs = np.abs(blurred[0] - blurred[1]).max(axis=2) > 32
    if mask is None:
        return float(differs.mean())
    return float(differs[mask].mean()) if mask.any() else 1.0


def _same_frame(a: np.ndarray, b: np.ndarray) -> Match | None:
    """Compare without moving anything, trying all 8 orientations of b."""
    thumb = cv2.resize(a, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    best = None
    for index, turned in enumerate(_orientations(b)):
        if abs(turned.shape[1] / turned.shape[0] * a.shape[0] / a.shape[1] - 1) > 0.03:
            continue
        small = cv2.resize(np.ascontiguousarray(turned), (32, 32), interpolation=cv2.INTER_AREA)
        distance = float(np.abs(small - thumb).mean())
        if best is None or distance < best[0]:
            best = (distance, index, turned)
    if best is None or best[0] > 25:
        return None
    _, index, turned = best
    size = min((a.shape[1], a.shape[0]), (turned.shape[1], turned.shape[0]))
    first = cv2.resize(a, size, interpolation=cv2.INTER_AREA)
    second = cv2.resize(np.ascontiguousarray(turned), size, interpolation=cv2.INTER_AREA)
    return Match(_changed_fraction(first, second), orientation=index)


@lru_cache(maxsize=20_000)  # small: a thousand keypoints per image
def _features(path: str, mtime_ns: int, mirrored: bool):
    """ORB keypoint positions and descriptors, computed once per image."""
    image = _work_image(path, mtime_ns)
    if mirrored:
        image = np.ascontiguousarray(np.fliplr(image))
    orb = cv2.ORB_create(nfeatures=1000, fastThreshold=10)
    keys, descriptors = orb.detectAndCompute(cv2.cvtColor(image, cv2.COLOR_RGB2GRAY), None)
    return np.float32([k.pt for k in keys]), descriptors


def _aligned(first: tuple[str, int], second: tuple[str, int]) -> Match | None:
    """Find b inside a (or a inside b) with keypoints, then compare the overlap."""
    a, b = _work_image(*first), _work_image(*second)
    keys_a, desc_a = _features(*first, False)
    best = None
    for mirrored in (False, True):
        candidate = np.ascontiguousarray(np.fliplr(b)) if mirrored else b
        keys_b, desc_b = _features(*second, mirrored)
        if desc_a is None or desc_b is None or len(keys_b) < 20:
            continue
        pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(desc_b, desc_a, k=2)
        good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < 0.75 * p[1].distance]
        if len(good) < 20:
            continue
        source = keys_b[[m.queryIdx for m in good]]
        target = keys_a[[m.trainIdx for m in good]]
        cv2.setRNGSeed(0)
        matrix, inliers = cv2.estimateAffinePartial2D(source, target, ransacReprojThreshold=2.5)
        if matrix is None or int(inliers.sum()) < 20 or inliers.mean() < 0.4:
            continue
        height, width = a.shape[:2]
        warped = cv2.warpAffine(candidate, matrix, (width, height), flags=cv2.INTER_LINEAR)
        mask = cv2.warpAffine(np.full(candidate.shape[:2], 255, np.uint8), matrix,
                              (width, height), flags=cv2.INTER_NEAREST)
        mask = cv2.erode(mask, np.ones((5, 5), np.uint8)) > 0
        overlap = mask.sum()
        scale = float(np.hypot(matrix[0, 0], matrix[0, 1]))
        covered_b = overlap / max(1.0, candidate.shape[0] * candidate.shape[1] * scale * scale)
        if max(overlap / (width * height), covered_b) < 0.85 or overlap < 0.3 * width * height:
            continue  # neither image is (mostly) contained in the other
        angle = float(np.degrees(np.arctan2(matrix[1, 0], matrix[0, 0])))
        quarter = int(round(angle / 90.0)) % 4
        identity_like = abs(scale - 1) < 0.01 and abs(angle) < 2 and a.shape == b.shape
        shift = float(np.hypot(matrix[0, 2], matrix[1, 2]))
        match = Match(
            changed=_changed_fraction(a, warped, mask),
            orientation=(4 if mirrored else 0) + (4 - quarter) % 4,
            cropped=bool(min(overlap / (width * height), covered_b) < 0.95),
            shifted=bool(identity_like and shift > 1.0 and not mirrored),
        )
        if best is None or match.changed < best.changed:
            best = match
        if best.changed < 0.02:
            break
    return best


@lru_cache(maxsize=100_000)
def compare(path_a: str, mtime_a: int, path_b: str, mtime_b: int) -> Match | None:
    """Verify a candidate pair by looking at the pixels. None means "not the same picture"."""
    first, second = (path_a, mtime_a), (path_b, mtime_b)
    try:
        a, b = _work_image(*first), _work_image(*second)
        if b.shape[0] * b.shape[1] > a.shape[0] * a.shape[1]:
            first, second, a, b = second, first, b, a
        direct = _same_frame(a, b)
        if direct is not None and direct.changed < 0.004:
            return direct
        aligned = _aligned(first, second)
    except (OSError, ValueError, SyntaxError, cv2.error):
        return None
    if aligned is not None and (direct is None or aligned.changed < direct.changed):
        return aligned
    return direct
