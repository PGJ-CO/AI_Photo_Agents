# tools/local_scraper_tool.py
# ============================================================
# Kavana Ventures Photo Agent — Enhanced Local Scraper
# Features:
#   ✅ MD5 duplicate detection & deletion
#   ✅ Progress save file (resume if interrupted)
#   ✅ Rate limiting between Gemini calls
#   ✅ HEIC to JPG conversion
#   ✅ Dry run mode (preview without moving files)
# ============================================================

import os
import sys
import time
import json
import hashlib
import shutil
from pathlib import Path
from collections import Counter

# ── Optional HEIC support ────────────────────────────────────
try:
    from PIL import Image
    import pillow_heif
    pillow_heif.register_heif_opener()
    HEIC_SUPPORTED = True
except ImportError:
    HEIC_SUPPORTED = False
    print("⚠️  pillow-heif not installed — HEIC files will be skipped.")
    print("   To enable: pip install pillow-heif\n")

from config import ONEDRIVE_BASE, IMAGE_EXTENSIONS

# ── Constants ────────────────────────────────────────────────
PROGRESS_FILE   = "/Users/neversummer74/kavana_photo_agent/output/scrape_progress.json"
DUPLICATE_LOG   = "/Users/neversummer74/kavana_photo_agent/output/duplicates_deleted.csv"
RATE_LIMIT_SEC  = 1.0   # Seconds to wait between Gemini API calls
CONVERTED_DIR   = "/Users/neversummer74/kavana_photo_agent/output/heic_converted"


# ── Hashing ──────────────────────────────────────────────────

def get_file_hash(filepath: str) -> str:
    """
    Generates an MD5 hash of the file's binary content.
    Identical content = identical hash, regardless of filename.
    """
    hasher = hashlib.md5()
    try:
        with open(filepath, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                hasher.update(chunk)
        return hasher.hexdigest()
    except Exception as e:
        print(f"   ⚠️  Could not hash {filepath}: {e}")
        return None


# ── HEIC Conversion ──────────────────────────────────────────

def convert_heic_to_jpg(heic_path: str) -> str:
    """
    Converts a HEIC file to JPG and saves it to CONVERTED_DIR.
    Returns the path to the converted JPG file.
    """
    if not HEIC_SUPPORTED:
        return None

    try:
        Path(CONVERTED_DIR).mkdir(parents=True, exist_ok=True)
        heic_file   = Path(heic_path)
        jpg_name    = heic_file.stem + ".jpg"
        jpg_path    = Path(CONVERTED_DIR) / jpg_name

        img = Image.open(heic_path)
        img.save(str(jpg_path), "JPEG", quality=95)
        print(f"   🔄 Converted HEIC → JPG: {jpg_name}")
        return str(jpg_path)

    except Exception as e:
        print(f"   ⚠️  HEIC conversion failed for {heic_path}: {e}")
        return None


# ── Path Helpers ─────────────────────────────────────────────

def extract_property_nickname(image_path: Path) -> str:
    """
    Extracts property folder name from path.
    .../Closed/Flips/1930 Verbena St, Denver, CO_80220/IMG.jpg
    → "1930 Verbena St, Denver, CO_80220"
    """
    base = Path(ONEDRIVE_BASE)
    try:
        rel_parts = image_path.relative_to(base).parts
        if len(rel_parts) >= 2:
            return rel_parts[1]
        elif len(rel_parts) == 1:
            return "Unknown-Property"
    except ValueError:
        pass
    return "Unknown-Property"


def get_category(image_path: Path) -> str:
    """
    Extracts category subfolder (e.g. 'Flips', 'Rentals').
    """
    base = Path(ONEDRIVE_BASE)
    try:
        rel_parts = image_path.relative_to(base).parts
        if len(rel_parts) >= 1:
            return rel_parts[0]
    except ValueError:
        pass
    return "Unknown-Category"


# ── Progress Save / Resume ───────────────────────────────────

def load_progress() -> dict:
    """
    Loads previously saved progress from JSON file.
    Returns dict of {file_hash: manifest_entry} for already-processed images.
    """
    if Path(PROGRESS_FILE).exists():
        try:
            with open(PROGRESS_FILE, "r") as f:
                data = json.load(f)
            print(f"📂 Resuming from saved progress ({len(data)} images already processed)")
            return data
        except Exception:
            print("⚠️  Could not load progress file — starting fresh")
    return {}


def save_progress(manifest: list):
    """
    Saves current manifest to JSON so we can resume if interrupted.
    """
    Path(PROGRESS_FILE).parent.mkdir(parents=True, exist_ok=True)
    progress = {item["file_hash"]: item for item in manifest}
    with open(PROGRESS_FILE, "w") as f:
        json.dump(progress, f, indent=2)


# ── Duplicate Deletion ───────────────────────────────────────

def delete_duplicates_from_output(output_folder: str, dry_run: bool = False) -> int:
    """
    Scans the already-organized output folder for duplicate images.
    Deletes duplicates, keeping the first occurrence found.
    Logs all deletions to DUPLICATE_LOG.

    Args:
        output_folder: Path to your sorted_images output folder
        dry_run: If True, only reports duplicates without deleting

    Returns:
        Number of duplicates found (and deleted if not dry_run)
    """
    print(f"\n{'='*55}")
    print(f"  🔍 SCANNING OUTPUT FOLDER FOR DUPLICATES")
    if dry_run:
        print(f"  ⚠️  DRY RUN MODE — No files will be deleted")
    print(f"{'='*55}")
    print(f"  Scanning: {output_folder}\n")

    seen_hashes  = {}   # hash → first file path
    duplicates   = []
    scanned      = 0

    output_path = Path(output_folder)
    if not output_path.exists():
        print(f"❌ Output folder not found: {output_folder}")
        return 0

    # Walk all sorted subfolders
    for root, dirs, files in os.walk(output_path):
        dirs[:] = [d for d in dirs if not d.startswith('.')]

        for filename in files:
            if filename.startswith('.'):
                continue

            ext = Path(filename).suffix.lower()
            if ext not in IMAGE_EXTENSIONS:
                continue

            full_path = Path(root) / filename
            file_hash = get_file_hash(str(full_path))

            if file_hash is None:
                continue

            scanned += 1

            if file_hash in seen_hashes:
                duplicates.append({
                    "duplicate_file":   str(full_path),
                    "original_file":    seen_hashes[file_hash],
                    "filename":         filename,
                    "hash":             file_hash
                })
                print(f"   🔁 Duplicate found: {filename}")
                print(f"      Keeping:  {seen_hashes[file_hash]}")
                print(f"      {'Would delete' if dry_run else 'Deleting'}: {full_path}")

                if not dry_run:
                    try:
                        os.remove(str(full_path))
                        print(f"      ✅ Deleted")
                    except Exception as e:
                        print(f"      ❌ Could not delete: {e}")
            else:
                seen_hashes[file_hash] = str(full_path)

    # Save duplicate log
    if duplicates:
        import csv
        Path(DUPLICATE_LOG).parent.mkdir(parents=True, exist_ok=True)
        with open(DUPLICATE_LOG, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["duplicate_file", "original_file", "filename", "hash"])
            writer.writeheader()
            writer.writerows(duplicates)
        print(f"\n📊 Duplicate log saved: {DUPLICATE_LOG}")

    # Summary
    print(f"\n{'='*55}")
    print(f"  📊 DUPLICATE SCAN SUMMARY")
    print(f"{'='*55}")
    print(f"  🔍 Files scanned:    {scanned}")
    print(f"  🔁 Duplicates found: {len(duplicates)}")
    if not dry_run:
        print(f"  🗑️  Duplicates deleted: {len(duplicates)}")
    print(f"{'='*55}\n")

    return len(duplicates)


# ── Rate Limiter ─────────────────────────────────────────────

def rate_limited_classify(classify_fn, image_path: str, rate_limit: float = RATE_LIMIT_SEC) -> dict:
    """
    Wraps a classification function with rate limiting.
    Waits `rate_limit` seconds between API calls to avoid quota errors.

    Usage in main.py:
        from tools.local_scraper_tool import rate_limited_classify
        from tools.vision_tool import classify_room
        result = rate_limited_classify(classify_room, image_path)
    """
    result = classify_fn(image_path)
    time.sleep(rate_limit)
    return result


# ── Main Scraper ─────────────────────────────────────────────

def scrape_local_properties(dry_run: bool = False, resume: bool = True) -> list:
    """
    MAIN FUNCTION — called by the Scraper Agent.

    Args:
        dry_run: If True, scans and reports without copying/moving files
        resume:  If True, skips already-processed images from previous run

    Returns:
        List of unique image dicts ready for classification
    """
    base = Path(ONEDRIVE_BASE)

    if not base.exists():
        raise FileNotFoundError(
            f"❌ OneDrive path not found:\n   {ONEDRIVE_BASE}\n   Is OneDrive synced?"
        )

    print(f"\n{'='*55}")
    print(f"  🏠 KAVANA VENTURES — LOCAL SCRAPER")
    if dry_run:
        print(f"  ⚠️  DRY RUN MODE — No files will be moved")
    print(f"{'='*55}")
    print(f"\n🔍 Scanning: {ONEDRIVE_BASE}")
    print(f"   (Walking all subfolders recursively...)\n")

    # Load previous progress if resuming
    previous_progress = load_progress() if resume else {}

    all_images   = []
    seen_hashes  = {}
    duplicates   = []
    skipped      = 0
    resumed      = 0

    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if not d.startswith('.')]

        for filename in files:
            if filename.startswith('.'):
                skipped += 1
                continue

            ext = Path(filename).suffix.lower()

            # Handle HEIC conversion
            full_path = Path(root) / filename
            if ext == ".heic":
                if HEIC_SUPPORTED:
                    converted = convert_heic_to_jpg(str(full_path))
                    if converted:
                        full_path = Path(converted)
                        ext = ".jpg"
                    else:
                        skipped += 1
                        continue
                else:
                    skipped += 1
                    continue

            if ext not in IMAGE_EXTENSIONS:
                skipped += 1
                continue

            # Hash the file
            file_hash = get_file_hash(str(full_path))
            if file_hash is None:
                skipped += 1
                continue

            # Check if already processed in a previous run
            if resume and file_hash in previous_progress:
                all_images.append(previous_progress[file_hash])
                seen_hashes[file_hash] = str(full_path)
                resumed += 1
                continue

            # Check for duplicates in current run
            if file_hash in seen_hashes:
                duplicates.append({
                    "duplicate_path": str(full_path),
                    "original_path":  seen_hashes[file_hash],
                    "filename":       filename,
                    "hash":           file_hash
                })
                print(f"   🔁 Duplicate skipped: {filename}")
                continue

            seen_hashes[file_hash] = str(full_path)
            property_nick = extract_property_nickname(full_path)
            category      = get_category(full_path)

            entry = {
                "local_path":        str(full_path),
                "property_nickname": property_nick,
                "category":          category,
                "original_filename": filename,
                "file_hash":         file_hash
            }
            all_images.append(entry)

    # Save progress for resume capability
    if not dry_run:
        save_progress(all_images)

    # ── Summary ──────────────────────────────────────────────
    print(f"\n{'='*55}")
    print(f"  📊 SCRAPE SUMMARY")
    print(f"{'='*55}")
    print(f"  ✅ Unique images found:      {len(all_images)}")
    print(f"  ♻️  Resumed from last run:    {resumed}")
    print(f"  🔁 Duplicates removed:       {len(duplicates)}")
    print(f"  ⏭️  Non-image files skipped:  {skipped}")
    print(f"{'='*55}\n")

    # Breakdown by property
    by_property = Counter(img["property_nickname"] for img in all_images)
    print("📂 Unique images per property:")
    for prop, count in sorted(by_property.items()):
        print(f"   • {prop}: {count} images")

    # Breakdown by category
    by_category = Counter(img["category"] for img in all_images)
    print("\n🏷️  Unique images per category:")
    for cat, count in sorted(by_category.items()):
        print(f"   • {cat}: {count} images")

    return all_images


# ── Direct Run Options ───────────────────────────────────────

if __name__ == "__main__":
    """
    Run modes:
      python -m tools.local_scraper_tool              → Full scrape
      python -m tools.local_scraper_tool dry          → Dry run (no file moves)
      python -m tools.local_scraper_tool dedupe       → Delete duplicates from output folder
      python -m tools.local_scraper_tool dedupe dry   → Preview duplicates without deleting
    """
    args = sys.argv[1:]

    if "dedupe" in args:
        # Run duplicate deletion on already-organized output folder
        output_folder = "/Users/neversummer74/kavana_photo_agent/output/sorted_images"
        dry_run = "dry" in args
        delete_duplicates_from_output(output_folder, dry_run=dry_run)

    else:
        # Run full scrape
        dry_run = "dry" in args
        manifest = scrape_local_properties(dry_run=dry_run)
        print(f"\nFirst 3 unique entries:")
        for item in manifest[:3]:
            print(f"  • {item['property_nickname']} → {item['original_filename']} (hash: {item['file_hash'][:8]}...)")