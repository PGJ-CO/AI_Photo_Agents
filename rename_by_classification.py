# rename_by_classification.py
# ============================================================
# Renames all sorted property photos using the format:
# {Room}_{PropertyNumber}_{Street}_{OrderNumber}
#
# Example:
#   Kitchen_1930_Verbena-St_001.jpeg
#   Bathroom_1930_Verbena-St_002.jpeg
#   Exterior_1930_Verbena-St_001.jpeg
#
# Works on already-sorted images in output/sorted_images/
# Uses EXIF date/time to determine order photos were taken
# Falls back to file modification time if no EXIF data
# ============================================================

import os
import re
import shutil
import pandas as pd
from pathlib import Path
from datetime import datetime
from PIL import Image
from PIL.ExifTags import TAGS
from config import OUTPUT_FOLDER, REPORT_PATH, IMAGE_EXTENSIONS


# ── EXIF / Timestamp Helpers ─────────────────────────────────

def get_exif_datetime(image_path: str) -> datetime:
    """
    Extracts the original capture datetime from EXIF metadata.
    Returns None if no EXIF data available.
    """
    try:
        img  = Image.open(image_path)
        exif = img._getexif()
        if not exif:
            return None

        for tag_id, value in exif.items():
            tag = TAGS.get(tag_id, tag_id)
            if tag == "DateTimeOriginal":
                return datetime.strptime(value, "%Y:%m:%d %H:%M:%S")
    except Exception:
        pass
    return None


def get_file_datetime(image_path: str) -> datetime:
    """
    Falls back to file modification time if no EXIF data.
    """
    try:
        mtime = Path(image_path).stat().st_mtime
        return datetime.fromtimestamp(mtime)
    except Exception:
        return datetime.min


def get_sort_datetime(image_path: str) -> datetime:
    """
    Gets the best available datetime for sorting.
    Prefers EXIF capture time, falls back to file modification time.
    """
    exif_dt = get_exif_datetime(image_path)
    if exif_dt:
        return exif_dt
    return get_file_datetime(image_path)


# ── Address Parser ───────────────────────────────────────────

def parse_address(property_nickname: str) -> tuple:
    """
    Parses a property nickname into (number, street) components.

    Examples:
      "1930-Verbena-St,-Denver,-CO_80220" → ("1930", "Verbena-St")
      "4521-Elm-Ave,-Denver,-CO_80210"    → ("4521", "Elm-Ave")
      "Unknown-Property"                  → ("000",  "Unknown")
    """
    # Remove everything after the first comma (city, state, zip)
    # e.g. "1930-Verbena-St,-Denver,-CO_80220" → "1930-Verbena-St"
    clean = property_nickname.split(",-")[0].strip()

    # Split into parts by dash
    parts = clean.split("-")

    if len(parts) >= 2:
        # First part is the street number
        number = parts[0]
        # Rest is the street name (rejoin with dash)
        street = "-".join(parts[1:])
        return number, street

    return "000", clean


# ── Main Renamer ─────────────────────────────────────────────

def rename_all_photos(dry_run: bool = False):
    """
    Renames all photos in output/sorted_images/ subfolders.

    Naming format: {Room}_{PropertyNumber}_{Street}_{OrderNumber}
    Example:       Kitchen_1930_Verbena-St_001.jpeg

    Args:
        dry_run: If True, shows what would be renamed without doing it
    """
    output_path = Path(OUTPUT_FOLDER)

    if not output_path.exists():
        print(f"❌ Output folder not found: {OUTPUT_FOLDER}")
        return

    print(f"\n{'='*60}")
    print(f"  🏷️  KAVANA VENTURES — PHOTO RENAMER")
    if dry_run:
        print(f"  ⚠️  DRY RUN MODE — No files will be renamed")
    print(f"{'='*60}\n")

    all_results  = []
    total_renamed = 0
    total_errors  = 0

    # Walk each room subfolder
    room_folders = sorted([
        f for f in output_path.iterdir()
        if f.is_dir() and not f.name.startswith('.')
    ])

    for room_folder in room_folders:
        room = room_folder.name
        print(f"\n📂 Processing room: {room}")
        print(f"   {'─'*50}")

        # Get all images in this room folder
        images = sorted([
            f for f in room_folder.iterdir()
            if f.suffix.lower() in IMAGE_EXTENSIONS
            and not f.name.startswith('.')
        ])

        if not images:
            print(f"   (empty folder)")
            continue

        # ── Group images by property ─────────────────────────
        # Extract property nickname from current filename
        # Current format: Room_PropertyNickname_NNN.ext
        property_groups = {}

        for img_path in images:
            stem  = img_path.stem
            parts = stem.split("_")

            # Extract property nickname (everything between
            # first and last underscore segments)
            if len(parts) >= 3:
                property_nick = "_".join(parts[1:-1])
            elif len(parts) == 2:
                property_nick = parts[1]
            else:
                property_nick = "Unknown-Property"

            if property_nick not in property_groups:
                property_groups[property_nick] = []
            property_groups[property_nick].append(img_path)

        # ── Process each property group ──────────────────────
        for property_nick, prop_images in sorted(property_groups.items()):

            # Parse address into number + street
            prop_number, street = parse_address(property_nick)

            print(f"\n   🏠 Property: {property_nick}")
            print(f"      Parsed:   #{prop_number} {street}")
            print(f"      Images:   {len(prop_images)}")

            # Sort images by capture datetime (order taken)
            print(f"      Sorting by capture time...")
            dated_images = []
            for img_path in prop_images:
                dt = get_sort_datetime(str(img_path))
                dated_images.append((dt, img_path))

            # Sort by datetime ascending (oldest first)
            dated_images.sort(key=lambda x: x[0])

            # ── Rename each image ────────────────────────────
            for order_num, (capture_dt, img_path) in enumerate(dated_images, start=1):
                ext          = img_path.suffix.lower()
                new_name     = f"{room}_{prop_number}_{street}_{order_num:03d}{ext}"
                new_path     = room_folder / new_name
                capture_str  = capture_dt.strftime("%Y-%m-%d %H:%M:%S")

                # Handle name collision (shouldn't happen but just in case)
                if new_path.exists() and new_path != img_path:
                    new_name = f"{room}_{prop_number}_{street}_{order_num:03d}_dup{ext}"
                    new_path = room_folder / new_name

                if dry_run:
                    print(f"      [{order_num:03d}] {img_path.name}")
                    print(f"            → {new_name}  (taken: {capture_str})")
                else:
                    try:
                        img_path.rename(new_path)
                        print(f"      ✅ [{order_num:03d}] {img_path.name}")
                        print(f"             → {new_name}")
                        total_renamed += 1
                    except Exception as e:
                        print(f"      ❌ Error renaming {img_path.name}: {e}")
                        total_errors += 1
                        new_name = img_path.name  # Keep original on error

                all_results.append({
                    "room":             room,
                    "property_number":  prop_number,
                    "street":           street,
                    "order_number":     order_num,
                    "original_name":    img_path.name,
                    "new_name":         new_name,
                    "capture_datetime": capture_str,
                    "status":           "dry_run" if dry_run else "renamed"
                })

    # ── Save Rename Report ───────────────────────────────────
    if all_results:
        rename_report_path = Path(OUTPUT_FOLDER).parent / "rename_report.csv"
        rename_df = pd.DataFrame(all_results)
        rename_df.to_csv(rename_report_path, index=False)
        print(f"\n📊 Rename report saved: {rename_report_path}")

    # ── Final Summary ────────────────────────────────────────
    print(f"\n{'='*60}")
    print(f"  ✅ RENAME COMPLETE")
    print(f"{'='*60}")
    print(f"  📸 Total photos processed: {len(all_results)}")
    if not dry_run:
        print(f"  ✅ Successfully renamed:   {total_renamed}")
        print(f"  ❌ Errors:                 {total_errors}")
    print(f"{'='*60}\n")

    # Room breakdown
    if all_results:
        df      = pd.DataFrame(all_results)
        summary = df.groupby("room")["new_name"].count().reset_index()
        summary.columns = ["Room", "Photo Count"]
        summary = summary.sort_values("Photo Count", ascending=False)
        print("📊 Photos per Room:")
        print(summary.to_string(index=False))
        print(f"\n{'─'*30}")
        print(f"  TOTAL: {summary['Photo Count'].sum()} photos")


# ── Entry Point ──────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    dry_run = "dry" in sys.argv[1:]
    rename_all_photos(dry_run=dry_run)
