# reorganize_to_property_structure.py
# ============================================================
# Reorganizes sorted photos from flat room structure into
# property-based structure with Before/During/After phases
#
# FROM: Sorted/[Room]/Room_Property_NNN.jpg
# TO:   Sorted/[Property]/Photos/[Room]/[Phase]/filename.jpg
#
# Finds ONLY files that actually exist on disk
# Resumes safely if interrupted
# ============================================================

import os
import sys
import json
import time
import shutil
from pathlib import Path

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:
    pass

from PIL import Image
from google import genai
from config import (
    GEMINI_API_KEY, GEMINI_MODEL,
    OUTPUT_FOLDER, IMAGE_EXTENSIONS
)
from tools.phase_detector import detect_phase

gemini_client  = genai.Client(api_key=GEMINI_API_KEY)
REORG_PROGRESS = "/Users/neversummer74/kavana_photo_agent/output/reorg_progress.json"
RATE_LIMIT_SEC = 1.0

# Known flat room folder names to scan
ROOM_FOLDER_NAMES = {
    "Kitchen", "Living-Room", "Bedroom", "Bathroom",
    "Dining-Room", "Office", "Garage", "Basement",
    "Laundry-Room", "Exterior", "Backyard", "Hallway",
    "Construction", "Documents", "Utility", "Unclassified"
}


def sanitize(name: str) -> str:
    return name.strip().replace("/", "-").replace("\\", "-")


def parse_filename(filename: str) -> tuple:
    """
    Parses Room_Property_NNN.ext → (room, property_nickname)
    Example: Kitchen_1930-Verbena-St_001.jpg → (Kitchen, 1930-Verbena-St)
    """
    stem  = Path(filename).stem
    parts = stem.split("_")

    if len(parts) >= 3:
        room          = parts[0]
        property_nick = "_".join(parts[1:-1])
        return room, property_nick
    elif len(parts) == 2:
        return parts[0], parts[1]
    return stem, "Unknown-Property"


def load_progress() -> set:
    if Path(REORG_PROGRESS).exists():
        try:
            data = json.load(open(REORG_PROGRESS))
            done = set(data.get("processed", []))
            print(f"♻️  Resuming — {len(done)} photos already reorganized")
            return done
        except Exception:
            pass
    return set()


def save_progress(processed: set):
    Path(REORG_PROGRESS).parent.mkdir(parents=True, exist_ok=True)
    json.dump(
        {"processed": list(processed)},
        open(REORG_PROGRESS, "w"),
        indent=2
    )


def find_flat_images(sorted_root: Path) -> list:
    """
    Finds ALL images that actually exist in flat room folders.
    Only scans known room folder names.
    Skips property folders (those containing a 'Photos' subfolder).
    """
    images = []
    for folder in sorted(sorted_root.iterdir()):
        if not folder.is_dir():
            continue
        # Skip property folders
        if (folder / "Photos").exists():
            continue
        # Only scan known room folders
        if folder.name not in ROOM_FOLDER_NAMES:
            continue
        # Find all images that actually exist
        for img in sorted(folder.iterdir()):
            if img.is_file() and img.suffix.lower() in IMAGE_EXTENSIONS:
                images.append(img)

    return images


def reorganize(dry_run: bool = False):
    sorted_root = Path(OUTPUT_FOLDER)

    if not sorted_root.exists():
        print(f"❌ Sorted folder not found: {OUTPUT_FOLDER}")
        return

    print(f"\n{'='*60}")
    print(f"  🏠 PROPERTY STRUCTURE REORGANIZER")
    if dry_run:
        print(f"  ⚠️  DRY RUN — No files will be moved")
    print(f"{'='*60}\n")

    # Find only files that actually exist on disk
    print("🔍 Scanning for images in flat room folders...")
    all_images = find_flat_images(sorted_root)
    print(f"✅ Found {len(all_images)} actual image files\n")

    if not all_images:
        print("✅ No photos left in flat structure — already reorganized!")
        return

    # Load progress
    processed = load_progress()
    remaining = [img for img in all_images if str(img) not in processed]

    print(f"📊 Status:")
    print(f"   Found in flat folders:    {len(all_images)}")
    print(f"   Already reorganized:      {len(processed)}")
    print(f"   Remaining to process:     {len(remaining)}\n")

    if not remaining:
        print("✅ All found images already processed!")
        return

    moved         = 0
    errors        = 0

    for i, img_path in enumerate(remaining):
        filename = img_path.name

        # Double-check file still exists
        if not img_path.exists():
            print(f"[{i+1}/{len(remaining)}] ⏭️  Gone: {filename}")
            processed.add(str(img_path))
            save_progress(processed)
            continue

        print(f"\n[{i+1}/{len(remaining)}] {filename}")

        # Parse room and property from filename
        room, property_nick = parse_filename(filename)
        print(f"   🏠 Property: {property_nick}")
        print(f"   🏷️  Room:     {room}")

                # Detect phase with Gemini Vision (skip in dry run)
        if dry_run:
            phase = "Unknown"
        else:
            try:
                phase = detect_phase(str(img_path), room)
                time.sleep(RATE_LIMIT_SEC)
            except Exception as e:
                print(f"   ⚠️  Phase detection failed: {e} — using Unknown")
                phase = "Unknown"
        print(f"   📅 Phase:    {phase}")

        # Build destination
        prop_clean  = sanitize(property_nick)
        room_clean  = sanitize(room)
        phase_clean = sanitize(phase)
        ext         = img_path.suffix.lower()
        stem        = img_path.stem

        dest_folder = (
            sorted_root /
            prop_clean /
            "Photos" /
            room_clean /
            phase_clean
        )
        new_filename = f"{phase_clean}_{stem}{ext}"
        dest_path    = dest_folder / new_filename

        if dry_run:
            print(f"   📋 Would move → {prop_clean}/Photos/{room_clean}/{phase_clean}/")
            processed.add(str(img_path))
            continue

        try:
            dest_folder.mkdir(parents=True, exist_ok=True)

            # Handle duplicate filenames
            counter = 1
            while dest_path.exists():
                dest_path = dest_folder / f"{stem}_{counter:03d}{ext}"
                counter  += 1

            shutil.move(str(img_path), str(dest_path))
            print(f"   ✅ → {prop_clean}/Photos/{room_clean}/{phase_clean}/{dest_path.name}")
            moved += 1

            # Remove empty source folder
            try:
                if img_path.parent.exists() and not any(img_path.parent.iterdir()):
                    img_path.parent.rmdir()
                    print(f"   🗑️  Removed empty: {img_path.parent.name}/")
            except Exception:
                pass

        except Exception as e:
            print(f"   ❌ Error: {e}")
            errors += 1
            continue

        # Save progress after every file
        processed.add(str(img_path))
        save_progress(processed)

    # Summary
    print(f"\n{'='*60}")
    print(f"  ✅ REORGANIZATION COMPLETE")
    print(f"{'='*60}")
    print(f"  📸 Total processed:      {len(remaining)}")
    if not dry_run:
        print(f"  ✅ Successfully moved:   {moved}")
        print(f"  ❌ True errors:          {errors}")
    print(f"{'='*60}\n")

    # Show property structure
    print("📂 Property folder structure:")
    for prop_folder in sorted(sorted_root.iterdir()):
        if not prop_folder.is_dir():
            continue
        if not (prop_folder / "Photos").exists():
            continue
        photo_count = sum(
            1 for f in prop_folder.rglob("*")
            if f.is_file() and f.suffix.lower() in IMAGE_EXTENSIONS
        )
        print(f"   • {prop_folder.name}: {photo_count} photos")


if __name__ == "__main__":
    args    = sys.argv[1:]
    dry_run = "dry" in args
    reorganize(dry_run=dry_run)