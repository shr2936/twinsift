# Twinsift

**Finds the twins. Keeps one. Deletes nothing.**

Twinsift finds copies of pictures, documents and other files in folders you choose, including
pictures that were renamed, resized, recompressed, converted, rotated, mirrored, cropped or
watermarked. You review them side by side, and "cleanup" only ever moves files into a
quarantine folder that you can undo with one click. Everything runs on your own computer, on
the CPU.

![Twinsift reviewing a group of look-alike pictures](docs/screenshot.png)

(The screenshot shows generated sample files.)

**Network use:** fully local. No cloud APIs, no telemetry, no CDN fonts or scripts. The network
is used only for the one-time package and model download during setup. The web server listens on
127.0.0.1 only.

## Setup and run (Windows)

```powershell
.\setup.ps1      # or setup.bat: creates .venv, installs packages, downloads the model (25 MB)
.\run.ps1        # or run.bat: opens http://127.0.0.1:8180/
```

Command line:

```powershell
.\run.ps1 scan  "D:\Photos" --html report.html --json report.json
.\run.ps1 clean "D:\Photos" "E:\Backup" --prefer "D:\Photos"   # dry run: changes nothing
.\run.ps1 clean "D:\Photos" --apply                            # quarantine exact copies only
.\run.ps1 batches
.\run.ps1 undo 20260101-120000-abc123
```

There is no default scan folder. Twinsift looks only where you point it.

To try it on synthetic files: `.\setup.ps1 -Dev`, then
`.venv\Scripts\python.exe tools\make_samples.py` and scan the new `sample_data` folder.

## Safety rules

| Rule | How it is enforced |
|---|---|
| Nothing is permanently deleted | Cleanup is a same-volume rename into `_Twinsift_Quarantine` inside the scanned folder |
| At least one file of every group stays | Checked in the browser and again in the engine |
| Only byte-identical copies are suggested | Look-alikes are never pre-ticked, and moving one needs a second confirmation |
| Likely intentional copies are not suggested | Folders named like backup, archive, snapshot, project or version, and git repositories |
| The file is still what you reviewed | SHA-256 of the file and of the copy being kept is re-read just before the move, and again after it |
| Undo never overwrites | An occupied path gets `name (restored).ext` |
| A tampered journal cannot move files elsewhere | Every journal path is re-validated on undo |
| System areas are left alone | Drive roots, Windows, Program Files, AppData and the profile root are refused; hidden, system, link, junction and cloud-only items are skipped |

"Send to Recycle Bin" is optional and limited to fixed drives and batches up to 1 GB, because
Windows can delete permanently when it cannot recycle. To undo after recycling, restore the
batch folder from the Recycle Bin first, then press Undo.

## How it works

```mermaid
flowchart LR
    U["Browser UI (127.0.0.1)"] -->|"token, Host and Origin checks"| S["Local server"]
    C["CLI"] --> E
    S --> E["Engine"]
    E --> W["Walk chosen folders (skips system, links, cloud-only)"]
    W --> F["Fingerprints"]
    F <--> DB[("SQLite cache: fingerprints and verdicts")]
    F --> M["DINOv2-small ONNX (CPU)"]
    F --> G["Group, verify, rank"]
    G --> Q["Quarantine and undo journal"]
    S --> Q
```

```mermaid
flowchart TD
    A["Same size?"] -->|"yes"| B["SHA-256: exact copies"]
    B --> K{"Kind?"}
    K -->|"picture"| P["Pixel hash: same picture, other file"]
    P --> H["Candidates: perceptual hash (8 orientations) or embedding neighbours"]
    H --> V["Verify pixels: align, then measure the changed area"]
    K -->|"document"| T["Extract text"]
    T --> SH["Same words, or shared 4-word runs"]
    V --> GR["Star-shaped groups around the best file"]
    SH --> GR
    B --> GR
    GR --> R["Review, then quarantine, then undo if wanted"]
```

Similar names are never evidence on their own. Files with look-alike names and different content
are listed separately as a warning.

Groups are built around one reference file and only include files that match it (plus strict
same-content links), so a chain of small changes cannot pull two unrelated files together.

## The model

DINOv2-small, int8 ONNX export (`Xenova/dinov2-small`, pinned revision and SHA-256; 24.5 MB;
Apache-2.0, original model by Meta). It only nominates candidate pairs: pixel verification makes
the decision.

Measured on the development set (embedding used alone, best threshold on the tested grid) and
on this laptop's CPU (i5-10210U, 4 threads):

| Model | Size | ms per image | Precision / recall / F1 |
|---|---|---|---|
| **DINOv2-small int8 (used)** | 24.5 MB | 149 | 0.88 / 0.71 / 0.79 |
| DINOv2-small fp32 | 88.5 MB | 171 | 0.89 / 0.76 / 0.82 |
| CLIP ViT-B/32 vision int8 | 89.1 MB | 92 | 0.50 / 0.63 / 0.56 |

CLIP is faster but groups pictures by subject, which is the wrong notion of "same" here. fp32 is
slightly better than int8 at 3.6 times the download, which does not matter once pixel verification
follows. The speeds are one short measurement on a shared laptop. `tools/download_models.py --all`
fetches the other two.

## Measured accuracy

Ground truth comes from `tools/make_samples.py`. Thresholds were tuned on seed 1; the numbers
below are from seed 1001, which was not used for tuning. Reproduce with `python tools/evaluate.py`.

**These are synthetic files** (drawn shapes and generated sentences). They are easier than real
photos and documents, the held-out set comes from the same generator, and there are only about a
dozen examples per transformation. Treat the figures as a regression check, not a promise.

**Pictures, each layer on its own and the full pipeline (pairs)**

| image layer | precision | recall |
|---|---|---|
| name only | 1.000 | 0.361 |
| size + SHA-256 | 1.000 | 0.257 |
| pixel hash | 1.000 | 0.281 |
| pHash <= 10 | 0.945 | 0.861 |
| DINOv2 cosine >= 0.95 | 0.902 | 0.737 |
| full pipeline | 0.985 | 1.000 |

**Documents**

| doc layer | precision | recall |
|---|---|---|
| name only | 0.872 | 0.547 |
| size + SHA-256 | 1.000 | 0.493 |
| same words | 1.000 | 0.627 |
| shingle Jaccard >= 0.45 | 1.000 | 1.000 |
| full pipeline | 1.000 | 1.000 |

**Other files**

| other layer | precision | recall |
|---|---|---|
| name only | 1.000 | 0.500 |
| size + SHA-256 | 1.000 | 1.000 |
| full pipeline | 1.000 | 1.000 |

**Recall per picture transformation**

| image transform | n | name only | size + SHA-256 | pixel hash | pHash <= 10 | DINOv2 cosine >= 0.95 | full pipeline |
|---|---|---|---|---|---|---|---|
| exact | 24 | 0.96 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| recompressed | 15 | 0.47 | 0.00 | 0.00 | 1.00 | 0.93 | 1.00 |
| cropped | 14 | 0.14 | 0.00 | 0.00 | 0.00 | 0.21 | 1.00 |
| renamed | 14 | 0.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| converted | 13 | 0.54 | 0.00 | 0.62 | 1.00 | 1.00 | 1.00 |
| rotated | 16 | 0.50 | 0.00 | 0.00 | 1.00 | 0.12 | 1.00 |
| flipped | 13 | 0.69 | 0.00 | 0.00 | 1.00 | 1.00 | 1.00 |
| resized | 16 | 0.25 | 0.00 | 0.00 | 1.00 | 1.00 | 1.00 |
| watermarked | 14 | 0.36 | 0.00 | 0.00 | 1.00 | 1.00 | 1.00 |

**Confusable pictures wrongly matched (count of pairs)**

| image hard negative | pairs | name only | size + SHA-256 | pixel hash | pHash <= 10 | DINOv2 cosine >= 0.95 | full pipeline |
|---|---|---|---|---|---|---|---|
| same_layout (wrongly matched) | 9 | 0 | 0 | 0 | 0 | 0 | 0 |
| burst (wrongly matched) | 27 | 0 | 0 | 0 | 17 | 27 | 5 |

**Recall per document transformation**

| doc transform | n | name only | size + SHA-256 | same words | shingle Jaccard >= 0.45 | full pipeline |
|---|---|---|---|---|---|---|
| exact | 32 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| other_format | 11 | 0.64 | 0.00 | 1.00 | 1.00 | 1.00 |
| renamed | 14 | 0.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| heavy_revision | 15 | 0.47 | 0.00 | 0.00 | 1.00 | 1.00 |
| revision | 13 | 0.46 | 0.00 | 0.00 | 1.00 | 1.00 |

**Confusable documents wrongly matched (count of pairs)**

| doc hard negative | pairs | name only | size + SHA-256 | same words | shingle Jaccard >= 0.45 | full pipeline |
|---|---|---|---|---|---|---|
| template (wrongly matched) | 45 | 0 | 0 | 0 | 0 | 0 |
| same_name (wrongly matched) | 6 | 6 | 0 | 0 | 0 | 0 |

The full pipeline found every replica pair of an original in this set. Its picture precision is
below 1 because of 5 of 27 burst-shot pairs, which it reports as edited copies. The embedding
misses most rotations and pHash misses crops; neither matters alone, because the other one (plus
verification) covers it. Name similarity finds under 40% of picture copies and wrongly pairs all
the unrelated documents that share a name.

## Throughput

3,307 generated files (1,801 small pictures, 397 MB), i5-10210U, 8 threads, no GPU. The laptop
was running other work, so expect variation.

| Run | Time | Files per second |
|---|---|---|
| Cold (nothing cached) | 420 s (235 s fingerprinting, 182 s verifying) | 7.9 |
| Repeat scan, everything cached | 4.8 s | 684 |

The verification stage took 294 s in a second timing, so treat cold figures as roughly 7 to 9
minutes. Large photographs will be slower to decode than these. Reproduce with `python tools/bench.py`.

## Limitations

- Pictures from a burst can be reported as "edited" copies when only a small object moved and the
  camera did not. They are never suggested for removal.
- Invoices or forms that differ in a few characters may look identical to the picture checks
  if they are scans or screenshots. Also never suggested.
- Text in scanned PDFs and in pictures is not read (no OCR). Very short documents are matched
  only exactly.
- "Same words" ignores case, punctuation, layout and embedded images.
- Video and audio are matched only byte for byte. Animated GIFs and multi-page TIFFs too.
- Heavy crops (under about 60% of the area) or large rotations by odd angles may be missed.
- Every link or reparse point is skipped, which can include some cloud-synced folders.
- The cache trusts path, size and modified time. A file rewritten with all three unchanged shows
  stale results until the cache (`data\cache.sqlite`) is removed; the check before moving still
  refuses to move it.
- Built and tested on Windows only.

## Extras included, and ideas for next

Included: preferred folder when choosing what to keep, identical-folder detection, "mark as
intentional", and same-name-different-content warnings.

Next: a native folder picker; OCR for scanned documents; video and audio fingerprints; a
"this folder is fully contained in that one" view; scheduled re-scans of chosen folders;
hard-link replacement as an alternative to removal; a faster neighbour index for very large
libraries.

## Tests

```powershell
.venv\Scripts\python.exe -m pytest
```

Licence: MIT. Dependencies keep their own licences (NumPy, OpenCV and pypdf are BSD or Apache
style, ONNX Runtime and python-docx MIT, Pillow MIT-CMU).
