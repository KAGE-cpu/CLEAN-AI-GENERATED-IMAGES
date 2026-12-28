#!/usr/bin/env python3
"""
clean_image_metadata.py
=======================
Strip ALL file-level metadata (EXIF, GPS, XMP, IPTC, Photoshop IRB,
C2PA / Content Credentials, ICC, comments, thumbnails) from images while
keeping the pixels, dimensions and visual content exactly the same.

Method (per image):
  1. Open with Pillow and report the metadata found (EXIF, XMP, IPTC,
     C2PA / Content Credentials, DigitalSourceType / Publisher labels).
  2. Create a brand-new Image object, paste the original pixels into it,
     and set new.info = {}  ->  nothing from the old file is carried over.
  3. Save as JPEG, quality=95, optimize=True, as "<base>-clean.jpg"
     (mirroring the source folder structure).
  4. Re-open the written file and verify that it is metadata-free.

Supported inputs: .webp, .png, .jpg, .jpeg

Usage:
    python clean_image_metadata.py [SOURCE_DIR] [-o OUTPUT_DIR]

Defaults: SOURCE_DIR = the directory holding this script,
          OUTPUT_DIR = <SOURCE_DIR>/cleaned

NOTE: this only removes identifiers stored in the file data. It does not
and cannot guarantee anything about pixel-based AI classifiers.
"""

import argparse
import json
import os
import sys

from PIL import Image, ImageFile

ImageFile.LOAD_TRUNCATED_IMAGES = False

SUPPORTED = (".webp", ".png", ".jpg", ".jpeg")
JPEG_QUALITY = 95

# Byte strings that must not survive cleaning (checked in the raw file bytes).
FORBIDDEN_BYTES = [
    b"trainedAlgorithmicMedia",
    b"DigitalSourceType",
    b"iptcExt",
    b"c2pa",
    b"C2PA",
    b"jumbf",
    b"JUMBF",
    b"contentauth",
    b"8BIM",          # Photoshop IRB / IPTC container
    b"Photoshop 3.0",
    b"FBMD",          # Facebook media-data blob seen in IPTC 2:40
    b"xmpmeta",
    b"http://ns.adobe.com/xap",
    b"Exif\x00\x00",
    b"ICC_PROFILE",
]

# Pillow info keys that indicate metadata we must not keep.
FORBIDDEN_INFO_KEYS = (
    "exif", "xmp", "XML:com.adobe.xmp", "iptc", "photoshop",
    "icc_profile", "c2pa", "jumbf", "comment", "transparency",
)

# Metadata labels mentioned in the brief, reported when found.
LABELS_OF_INTEREST = [
    "trainedAlgorithmicMedia",
    "DigitalSourceType",
    "Publisher",
    "Meta",
    "FBMD",
    "c2pa",
    "C2PA",
]


def find_images(root):
    """Recursively collect supported image files, skipping output dirs/.git."""
    skip_dirs = {".git", "cleaned", "__pycache__", "node_modules"}
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs)
        for name in sorted(filenames):
            if os.path.splitext(name)[1].lower() in SUPPORTED:
                path = os.path.join(dirpath, name)
                found.append(os.path.relpath(path, root))
    return sorted(found)


def describe_metadata(im, raw):
    """Inspect and describe the metadata present in an opened image."""
    report = {
        "format": im.format,
        "mode": im.mode,
        "size": im.size,
        "exif_entries": 0,
        "exif_blob_bytes": 0,
        "xmp": False,
        "iptc": False,
        "photoshop_irb": False,
        "c2pa": False,
        "icc_profile": False,
        "info_keys": list(im.info.keys()),
        "found_labels": [],
    }

    try:
        exif = im.getexif()
        report["exif_entries"] = len(exif)
    except Exception:
        report["exif_entries"] = 0
    report["exif_blob_bytes"] = len(im.info.get("exif", b"") or b"")

    report["xmp"] = any(
        k in im.info for k in ("xmp", "XML:com.adobe.xmp")
    ) or b"xmpmeta" in raw

    report["photoshop_irb"] = "photoshop" in im.info or b"8BIM" in raw
    report["iptc"] = (
        "iptc" in im.info
        or (report["photoshop_irb"] and b"\x1c\x02" in raw)
    )
    report["c2pa"] = any(m in raw for m in (b"c2pa", b"C2PA", b"jumbf", b"JUMBF", b"contentauth"))
    report["icc_profile"] = "icc_profile" in im.info

    found = []
    for label in LABELS_OF_INTEREST:
        if label.encode() in raw:
            found.append(label)
    report["found_labels"] = found

    # Show what the Photoshop IRB actually carries (e.g. IPTC 2:40 / FBMD).
    ps = im.info.get("photoshop")
    if isinstance(ps, dict):
        detail = {}
        for res_id, value in ps.items():
            if isinstance(value, bytes):
                text = value.decode("latin-1")
                printable = "".join(c if 32 <= ord(c) < 127 else "." for c in text)
                detail["0x%04x" % res_id] = printable[:160]
            else:
                detail["0x%04x" % res_id] = str(value)[:160]
        report["photoshop_resources"] = detail
    return report


def flatten_to_rgb(im):
    """Return an RGB copy of `im` that shares no state with the source file."""
    if im.mode == "RGB":
        return im.copy()

    if im.mode in ("RGBA", "LA", "PA") or (
        im.mode == "P" and "transparency" in im.info
    ):
        rgba = im.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[-1])
        return background

    return im.convert("RGB")


def clean_image(src_path, dst_path):
    """Paste pixels into a brand-new image and save as metadata-free JPEG."""
    with Image.open(src_path) as src:
        src.load()
        before = describe_metadata(src, open(src_path, "rb").read())
        width, height = src.size

        # Brand-new image object: no .info, no exif, no icc_profile inherited.
        new_im = Image.new("RGB", (width, height))
        new_im.paste(flatten_to_rgb(src))
        new_im.info = {}

    os.makedirs(os.path.dirname(dst_path) or ".", exist_ok=True)
    new_im.save(
        dst_path,
        format="JPEG",
        quality=JPEG_QUALITY,
        optimize=True,
        # Explicitly pass nothing that could re-introduce metadata.
        exif=b"",
        icc_profile=None,
    )
    return before, (width, height)


def verify_image(dst_path, expected_size):
    """Re-open the cleaned file and prove it carries no metadata."""
    problems = []

    with open(dst_path, "rb") as fh:
        raw = fh.read()

    with Image.open(dst_path) as im:
        im.load()
        size = im.size
        if im.format != "JPEG":
            problems.append("not a JPEG")
        if im.mode != "RGB":
            problems.append("mode is %s (expected RGB)" % im.mode)
        if size != expected_size:
            problems.append(
                "dimension changed %s -> %s" % (expected_size, size)
            )

        exif = im.getexif()
        if len(exif) != 0:
            problems.append("EXIF present (%d entries)" % len(exif))
        if im.info.get("exif"):
            problems.append("raw EXIF blob present")

        bad_keys = [k for k in FORBIDDEN_INFO_KEYS if k in im.info]
        if bad_keys:
            problems.append("info keys present: %s" % bad_keys)

    hits = [m.decode("latin-1", "replace") for m in FORBIDDEN_BYTES if m in raw]
    if hits:
        problems.append("forbidden byte strings: %s" % hits)

    return problems, size, len(raw)


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", default=here,
                        help="folder with the original images (default: script folder)")
    parser.add_argument("-o", "--output", default=None,
                        help="folder for cleaned JPEGs (default: <source>/cleaned)")
    args = parser.parse_args()

    source = os.path.abspath(args.source)
    output = os.path.abspath(args.output or os.path.join(source, "cleaned"))

    images = find_images(source)
    print("Source : %s" % source)
    print("Output : %s" % output)
    print("Supported images found: %d" % len(images))
    print()

    cleaned, failed = [], []

    for rel in images:
        src_path = os.path.join(source, rel)
        base = os.path.splitext(os.path.basename(rel))[0]
        rel_dir = os.path.dirname(rel)
        dst_rel = os.path.join(rel_dir, "%s-clean.jpg" % base)
        dst_path = os.path.join(output, dst_rel)

        print("-" * 70)
        print("SOURCE: %s" % rel)
        try:
            before, size = clean_image(src_path, dst_path)
            print("  %s %sx%s -> mode %s" % (before["format"], size[0], size[1], before["mode"]))
            print("  metadata found before cleaning:")
            print("    EXIF            : %d entries (blob %d bytes)"
                  % (before["exif_entries"], before["exif_blob_bytes"]))
            print("    XMP             : %s" % ("yes" if before["xmp"] else "no"))
            print("    IPTC            : %s" % ("yes" if before["iptc"] else "no"))
            print("    Photoshop IRB   : %s" % ("yes" if before["photoshop_irb"] else "no"))
            print("    C2PA/Credentials: %s" % ("yes" if before["c2pa"] else "no"))
            print("    ICC profile     : %s" % ("yes" if before["icc_profile"] else "no"))
            print("    info keys       : %s" % before["info_keys"])
            if before.get("photoshop_resources"):
                print("    IRB contents    : %s" % before["photoshop_resources"])
            print("    labels matched  : %s"
                  % (before["found_labels"] or "none (no trainedAlgorithmicMedia / "
                                               "DigitalSourceType / Publisher=Meta)"))

            problems, got_size, nbytes = verify_image(dst_path, size)
            if problems:
                print("  VERIFY: FAILED -> %s" % "; ".join(problems))
                failed.append({"file": rel, "output": dst_rel, "reason": "; ".join(problems)})
            else:
                print("  VERIFY: PASS -> %s (%d bytes) no EXIF, no XMP/IPTC, "
                      "no C2PA byte strings" % (dst_rel, nbytes))
                cleaned.append({"source": rel, "output": dst_rel,
                                "size": list(got_size), "bytes": nbytes})
        except Exception as exc:  # noqa: BLE001
            print("  ERROR: %s" % exc)
            failed.append({"file": rel, "output": dst_rel, "reason": "%s: %s" % (type(exc).__name__, exc)})

    report = {
        "source_images": len(images),
        "cleaned": len(cleaned),
        "failed": len(failed),
        "cleaned_files": cleaned,
        "failed_files": failed,
    }
    with open(os.path.join(output, "cleaning-report.json"), "w") as fh:
        json.dump(report, fh, indent=2)

    print()
    print("=" * 70)
    print("Repo images found : %d" % len(images))
    print("Cleaned + verified: %d" % len(cleaned))
    print("Failed / skipped  : %d" % len(failed))
    for item in failed:
        print("  FAILED %s -> %s" % (item["file"], item["reason"]))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
