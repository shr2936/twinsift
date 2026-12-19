"""Create a synthetic corpus of pictures and documents with a ground-truth manifest.

Everything is drawn or written by this script from a seed; no real files are read.
Files with the same "family" are replicas of one another. Anything else is not, including
the deliberately confusing cases (same layout, burst shots, templates, same name).
"""
from __future__ import annotations

import argparse
import csv
import html
import io
import json
import os
import random
import shutil
from pathlib import Path

import docx
from PIL import Image, ImageDraw, ImageEnhance, ImageFont
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas

PROJECT = Path(__file__).resolve().parent.parent
MARKER = "manifest.json"

IMAGE_TRANSFORMS = ["exact", "renamed", "resized", "recompressed", "converted", "rotated",
                    "flipped", "cropped", "watermarked"]
DOC_TRANSFORMS = ["exact", "renamed", "revision", "heavy_revision", "other_format"]
FOLDERS = ["photos", "photos/2024 trip", "downloads", "work/reports", "work/shared", "misc"]
INTENTIONAL = ["backup", "backup/2023", "website_project_v2/assets", "my-repo/docs"]

WORDS = ("river budget garden meeting window policy orange engine harbor lesson market bridge "
         "doctor planet ticket recipe signal forest invoice travel camera studio museum winter "
         "summer report client design review update record schedule delivery contract office "
         "library station island valley coffee letter project sample method result figure table "
         "team plan cost rate stock order price quality support network system process value "
         "small large early late quiet bright annual weekly local global public private simple "
         "careful steady recent final common direct open moved grew fell agreed checked shipped "
         "noted asked planned built tested closed reached offered showed needed gave kept found "
         "the a of to in for on with at from by and or but while after before because").split()


class Corpus:
    def __init__(self, out: Path, seed: int):
        self.out, self.seed = out, seed
        self.rng = random.Random(seed)
        self.files: list[dict] = []
        self.used: set[str] = set()

    def place(self, name: str, folder: str | None = None) -> Path:
        folder = folder or self.rng.choice(FOLDERS)
        stem, suffix = os.path.splitext(name)
        candidate, n = f"{folder}/{name}", 2
        while candidate.lower() in self.used:
            candidate, n = f"{folder}/{stem}_{n}{suffix}", n + 1
        self.used.add(candidate.lower())
        path = self.out / candidate
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def record(self, path: Path, family: str, kind: str, transform: str, negative: str | None = None):
        # A fixed, seeded timestamp: originals are older than their variants.
        age = 0 if transform == "original" else self.rng.randint(1, 500) * 3600
        os.utime(path, (1_600_000_000 + age, 1_600_000_000 + age))
        self.files.append({"path": path.relative_to(self.out).as_posix(), "family": family,
                           "kind": kind, "transform": transform, "negative": negative})

    def copy_name(self, original: Path, transform: str) -> tuple[str, str | None]:
        """A realistic name for a variant, and sometimes an 'intentional' folder for it."""
        stem, suffix = original.stem, original.suffix
        if transform == "renamed":
            stem = f"{self.rng.choice(['scan', 'IMG', 'file', 'doc', 'export'])}_{self.rng.randint(1000, 99999)}"
        elif transform == "exact":
            stem = self.rng.choice([stem, f"{stem} (1)", f"{stem} - Copy", stem])
        else:
            stem = self.rng.choice([stem, f"{stem}_edit", f"{stem} (2)",
                                    f"new_{self.rng.randint(100, 999)}"])
        folder = None
        if transform == "exact" and self.rng.random() < 0.25:
            folder = self.rng.choice(INTENTIONAL)
        return stem + suffix, folder


# ---------------------------------------------------------------- pictures

def colour(rng: random.Random) -> tuple[int, int, int]:
    return tuple(rng.randint(10, 245) for _ in range(3))


def shape(draw: ImageDraw.ImageDraw, rng: random.Random, box: tuple[int, int, int, int]):
    x0, y0, x1, y1 = box
    x, y = rng.randint(x0, x1), rng.randint(y0, y1)
    w, h = rng.randint(20, 160), rng.randint(20, 140)
    kind = rng.choice(["ellipse", "rectangle", "polygon", "line"])
    if kind == "polygon":
        points = [(x + rng.randint(-w, w), y + rng.randint(-h, h)) for _ in range(rng.randint(3, 6))]
        draw.polygon(points, fill=colour(rng))
    elif kind == "line":
        draw.line([x, y, x + w, y + rng.randint(-h, h)], fill=colour(rng), width=rng.randint(3, 12))
    else:
        getattr(draw, kind)([x, y, x + w, y + h], fill=colour(rng), outline=colour(rng), width=3)


def backdrop(rng: random.Random, size: tuple[int, int]) -> Image.Image:
    top, bottom = colour(rng), colour(rng)
    ramp = Image.linear_gradient("L").resize(size)
    image = Image.composite(Image.new("RGB", size, bottom), Image.new("RGB", size, top), ramp)
    grain = Image.frombytes("L", (size[0] // 4, size[1] // 4),
                            rng.randbytes((size[0] // 4) * (size[1] // 4))).resize(size)
    return Image.blend(image, grain.convert("RGB"), 0.12)


def scene(rng: random.Random, size: tuple[int, int]) -> Image.Image:
    image = backdrop(rng, size)
    draw = ImageDraw.Draw(image)
    for _ in range(rng.randint(18, 40)):
        shape(draw, rng, (0, 0, size[0], size[1]))
    for _ in range(rng.randint(2, 5)):
        label = " ".join(rng.choice(WORDS) for _ in range(2)).title()
        draw.text((rng.randint(0, size[0] - 200), rng.randint(0, size[1] - 40)), label,
                  fill=colour(rng), font=ImageFont.load_default(rng.randint(18, 34)))
    return image


def layout_card(rng: random.Random, style: int, size=(800, 600)) -> Image.Image:
    """Same header, footer and grid for a given style; different content each call."""
    frame = random.Random(style)
    image = Image.new("RGB", size, (245, 243, 238))
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, size[0], 90], fill=colour(frame))
    draw.text((30, 24), "Quarterly Overview", fill="white", font=ImageFont.load_default(36))
    draw.rectangle([0, size[1] - 50, size[0], size[1]], fill=colour(frame))
    for column in range(3):
        x = 30 + column * 255
        draw.rectangle([x, 120, x + 230, 520], outline=(120, 120, 120), width=2)
        for _ in range(5):
            shape(draw, rng, (x + 5, 130, x + 100, 400))
        for line in range(4):
            draw.text((x + 10, 420 + line * 22), " ".join(rng.choice(WORDS) for _ in range(3)),
                      fill=(30, 30, 30), font=ImageFont.load_default(16))
    return image


def save_picture(image: Image.Image, path: Path, quality: int = 92):
    suffix = path.suffix.lower()
    if suffix in (".jpg", ".jpeg", ".webp"):
        image.save(path, quality=quality)
    else:
        image.save(path)


def vary(image: Image.Image, transform: str, rng: random.Random) -> tuple[Image.Image, dict]:
    w, h = image.size
    if transform == "resized":
        factor = rng.choice([0.35, 0.5, 0.75, 1.5])
        return image.resize((int(w * factor), int(h * factor)), Image.Resampling.LANCZOS), {}
    if transform == "recompressed":
        return image, {"quality": rng.randint(25, 65)}
    if transform == "rotated":
        return image.transpose(rng.choice([Image.Transpose.ROTATE_90, Image.Transpose.ROTATE_180,
                                           Image.Transpose.ROTATE_270])), {}
    if transform == "flipped":
        return image.transpose(Image.Transpose.FLIP_LEFT_RIGHT), {}
    if transform == "cropped":
        keep = rng.uniform(0.72, 0.9)
        cw, ch = int(w * keep), int(h * keep)
        x, y = rng.randint(0, w - cw), rng.randint(0, h - ch)
        return image.crop((x, y, x + cw, y + ch)), {}
    if transform == "watermarked":
        layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
        font = ImageFont.load_default(max(24, w // 12))
        ImageDraw.Draw(layer).text((rng.randint(20, w // 3), rng.randint(h // 2, h - h // 6)),
                                   "SAMPLE DRAFT", fill=(255, 255, 255, 170), font=font)
        return Image.alpha_composite(image.convert("RGBA"), layer).convert("RGB"), {}
    return image, {}


def make_images(corpus: Corpus, families: int, per_family: int):
    rng = corpus.rng
    transforms = list(IMAGE_TRANSFORMS)
    cursor = 0
    for index in range(families):
        family = f"img{index:03d}"
        image = scene(rng, rng.choice([(800, 600), (960, 640), (720, 720), (640, 900)]))
        suffix = rng.choice([".jpg", ".jpg", ".jpg", ".png"])
        original = corpus.place(f"{rng.choice(WORDS)}_{rng.choice(WORDS)}{suffix}")
        save_picture(image, original)
        corpus.record(original, family, "image", "original")
        decoded = Image.open(original).convert("RGB")
        for _ in range(per_family):
            transform = transforms[cursor % len(transforms)]
            cursor += 1
            name, folder = corpus.copy_name(original, transform)
            if transform == "converted":
                other = rng.choice([s for s in (".png", ".webp", ".bmp", ".jpg") if s != suffix])
                name = Path(name).stem + other
            path = corpus.place(name, folder)
            if transform in ("exact", "renamed"):
                shutil.copyfile(original, path)
            else:
                changed, options = vary(decoded, transform, rng)
                if transform == "recompressed" and path.suffix.lower() == ".png":
                    path = corpus.place(path.stem + ".jpg", folder)
                save_picture(changed, path, **options)
            corpus.record(path, family, "image", transform)

    for index in range(max(2, families // 4)):  # same layout, different content
        style = corpus.seed * 1000 + index
        for part in "ab":
            path = corpus.place(f"overview_{index}{part}.png")
            save_picture(layout_card(rng, style), path)
            corpus.record(path, f"layout{index}{part}", "image", "original", "same_layout")

    for index in range(max(2, families // 4)):  # burst shots: separate photos of one scene
        base = backdrop(rng, (900, 700))
        draw = ImageDraw.Draw(base)
        for _ in range(30):
            shape(draw, rng, (0, 0, 900, 700))
        start_x, start_y, ball = rng.randint(100, 500), rng.randint(100, 450), colour(rng)
        handheld = index % 2 == 0  # half of the bursts also move the camera
        for shot in range(3):
            frame = base.copy()
            x, y = start_x + shot * rng.randint(60, 110), start_y + shot * rng.randint(-30, 30)
            ImageDraw.Draw(frame).ellipse([x, y, x + 130, y + 130], fill=ball, outline="black", width=4)
            dx, dy = (rng.randint(2, 14), rng.randint(2, 14)) if handheld else (7, 7)
            frame = frame.crop((dx, dy, dx + 800, dy + 600))
            frame = ImageEnhance.Brightness(frame).enhance(rng.uniform(0.97, 1.03))
            path = corpus.place(f"burst_{index}_{shot}.jpg", "photos/2024 trip")
            save_picture(frame, path, quality=90)
            corpus.record(path, f"burst{index}_{shot}", "image", "original", "burst")


# ---------------------------------------------------------------- documents

def sentence(rng: random.Random) -> str:
    words = [rng.choice(WORDS) for _ in range(rng.randint(7, 16))]
    if rng.random() < 0.3:
        words.insert(rng.randrange(len(words)), str(rng.randint(2, 4000)))
    return " ".join(words).capitalize() + "."


def paragraphs(rng: random.Random) -> list[str]:
    return [" ".join(sentence(rng) for _ in range(rng.randint(3, 6))) for _ in range(rng.randint(3, 8))]


def revise(rng: random.Random, paras: list[str], share: float) -> list[str]:
    """Replace, insert or delete roughly `share` of the sentences."""
    split = [[s.strip() + "." for s in p.split(".") if s.strip()] for p in paras]
    total = sum(len(p) for p in split)
    for _ in range(max(1, round(total * share))):
        p = rng.choice([p for p in split if p])
        at, action = rng.randrange(len(p)), rng.choice(["replace", "replace", "insert", "delete"])
        if action == "replace":
            p[at] = sentence(rng)
        elif action == "insert":
            p.insert(at, sentence(rng))
        elif len(p) > 1:
            del p[at]
    return [" ".join(p) for p in split if p]


def write_document(path: Path, title: str, paras: list[str]):
    suffix = path.suffix.lower()
    if suffix == ".txt":
        path.write_text("\n\n".join([title, *paras]), encoding="utf-8")
    elif suffix == ".md":
        path.write_text("\n\n".join([f"# {title}", *paras]), encoding="utf-8")
    elif suffix == ".html":
        body = "".join(f"<p>{html.escape(p)}</p>" for p in paras)
        path.write_text(f"<!doctype html><meta charset='utf-8'><style>p{{margin:1em}}</style>"
                        f"<h1>{html.escape(title)}</h1>{body}", encoding="utf-8")
    elif suffix == ".docx":
        document = docx.Document()
        document.add_heading(title, 1)
        for p in paras:
            document.add_paragraph(p)
        document.save(path)
    elif suffix == ".pdf":
        page = canvas.Canvas(str(path), pagesize=A4, invariant=1)
        y = 800
        for block in [title, *paras]:
            for line in simpleSplit(block, "Helvetica", 11, 480):
                if y < 60:
                    page.showPage()
                    y = 800
                page.setFont("Helvetica", 11)
                page.drawString(56, y, line)
                y -= 15
            y -= 10
        page.save()
    else:
        raise ValueError(suffix)


def table_rows(rng: random.Random, count: int) -> list[list[str]]:
    return [[f"SKU{rng.randint(1000, 9999)}", rng.choice(WORDS), rng.choice(WORDS),
             str(rng.randint(1, 500)), f"{rng.uniform(1, 900):.2f}"] for _ in range(count)]


def write_csv(path: Path, rows: list[list[str]]):
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["code", "item", "region", "quantity", "price"])
    writer.writerows(rows)
    path.write_text(buffer.getvalue(), encoding="utf-8")


def invoice(rng: random.Random, number: int) -> list[str]:
    """A fixed template where only the particulars differ."""
    items = "; ".join(f"{rng.randint(1, 9)} x {rng.choice(WORDS)} {rng.choice(WORDS)} at {rng.randint(5, 900)}"
                      for _ in range(rng.randint(3, 7)))
    return [f"Invoice number {number} issued to customer {rng.choice(WORDS).title()} "
            f"{rng.choice(WORDS).title()} on day {rng.randint(1, 28)} of month {rng.randint(1, 12)}.",
            f"Items supplied: {items}.",
            "Payment is due within thirty days of the date of this invoice. Please quote the "
            "invoice number with your transfer.",
            f"Total amount payable is {rng.randint(100, 9000)}. Thank you for your business."]


def make_documents(corpus: Corpus, families: int, per_family: int):
    rng = corpus.rng
    formats = [".txt", ".md", ".html", ".docx", ".pdf", ".csv"]
    cursor = 0
    for index in range(families):
        family, suffix = f"doc{index:03d}", formats[index % len(formats)]
        title = f"{rng.choice(WORDS)} {rng.choice(WORDS)} notes".title()
        original = corpus.place(f"{title.lower().replace(' ', '_')}{suffix}")
        if suffix == ".csv":
            body = table_rows(rng, rng.randint(30, 80))
            write_csv(original, body)
        else:
            body = paragraphs(rng)
            write_document(original, title, body)
        corpus.record(original, family, "doc", "original")
        for _ in range(per_family):
            transform = DOC_TRANSFORMS[cursor % len(DOC_TRANSFORMS)]
            cursor += 1
            if suffix == ".csv" and transform == "other_format":
                transform = "exact"
            name, folder = corpus.copy_name(original, transform)
            if transform == "other_format":
                name = Path(name).stem + rng.choice([f for f in formats[:5] if f != suffix])
            path = corpus.place(name, folder)
            if transform in ("exact", "renamed"):
                shutil.copyfile(original, path)
            elif suffix == ".csv":
                changed = [row[:] for row in body]
                for _ in range(max(1, round(len(changed) * (0.05 if transform == "revision" else 0.15)))):
                    changed[rng.randrange(len(changed))] = table_rows(rng, 1)[0]
                write_csv(path, changed)
            elif transform == "other_format":
                write_document(path, title, body)
            else:
                share = 0.07 if transform == "revision" else 0.2
                write_document(path, title, revise(rng, body, share))
            corpus.record(path, family, "doc", transform)

    for index in range(max(4, families // 3)):  # one template, different particulars
        path = corpus.place(f"invoice_{2400 + index}{rng.choice(['.docx', '.pdf', '.txt'])}")
        write_document(path, "Invoice", invoice(rng, 2400 + index))
        corpus.record(path, f"invoice{index}", "doc", "original", "template")

    for index in range(max(2, families // 5)):  # same file name, unrelated content
        for part, folder in (("a", "work/reports"), ("b", "work/shared")):
            path = corpus.place(f"meeting_notes_{index}.txt", folder)
            write_document(path, "Meeting notes", paragraphs(rng))
            corpus.record(path, f"samename{index}{part}", "doc", "original", "same_name")


def make_others(corpus: Corpus, families: int):
    """Archives, audio and so on: only byte-level matching applies to these."""
    rng = corpus.rng
    for index in range(families):
        family = f"bin{index:03d}"
        suffix = rng.choice([".zip", ".mp3", ".dat", ".iso"])
        original = corpus.place(f"{rng.choice(WORDS)}_{index}{suffix}")
        data = rng.randbytes(rng.randint(20_000, 200_000))
        original.write_bytes(data)
        corpus.record(original, family, "other", "original")
        for transform in ("exact", "renamed")[: 1 + index % 2]:
            name, folder = corpus.copy_name(original, transform)
            path = corpus.place(name, folder)
            shutil.copyfile(original, path)
            corpus.record(path, family, "other", transform)
        twin = corpus.place(f"{original.stem}_b{suffix}")  # same size, different bytes
        twin.write_bytes(rng.randbytes(len(data)))
        corpus.record(twin, f"samesize{index}", "other", "original", "same_size")


def make_mirror(corpus: Corpus):
    """A whole folder copied, the classic 'did I already back this up?' case."""
    for entry in [f for f in corpus.files if f["path"].startswith("work/shared/")]:
        source = corpus.out / entry["path"]
        target = corpus.place(source.name, "work/shared - Copy")
        shutil.copyfile(source, target)
        label = "exact" if entry["transform"] == "original" else entry["transform"]
        corpus.record(target, entry["family"], entry["kind"], label)


def generate(out: Path, seed: int, image_families: int, doc_families: int,
             per_image: int = 3, per_doc: int = 2, others: int = 6) -> dict:
    out = Path(out).resolve()
    if out.exists() and any(out.iterdir()):
        if not (out / MARKER).is_file():
            raise SystemExit(f"{out} is not empty and was not made by this script; leaving it alone.")
        shutil.rmtree(out)  # only ever a previous synthetic corpus
    out.mkdir(parents=True, exist_ok=True)
    corpus = Corpus(out, seed)
    make_images(corpus, image_families, per_image)
    make_documents(corpus, doc_families, per_doc)
    make_others(corpus, others)
    make_mirror(corpus)
    repo = out / "my-repo" / ".git"
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    manifest = {"seed": seed, "files": corpus.files}
    (out / MARKER).write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=PROJECT / "sample_data")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--images", type=int, default=18, help="picture families")
    parser.add_argument("--docs", type=int, default=15, help="document families")
    parser.add_argument("--per-image", type=int, default=3)
    parser.add_argument("--per-doc", type=int, default=2)
    args = parser.parse_args()
    manifest = generate(args.out, args.seed, args.images, args.docs, args.per_image, args.per_doc)
    print(f"{len(manifest['files'])} files written to {args.out}")


if __name__ == "__main__":
    main()
