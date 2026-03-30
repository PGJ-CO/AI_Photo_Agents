# reclassify_unclassified.py
# ============================================================
# Re-classifies all images in the Unclassified folder
# Moves them to correct room folders using working Gemini Vision
# ============================================================

import os
import shutil
import pandas as pd
from pathlib import Path
from tools.vision_tool import classify_room
from tools.local_scraper_tool import rate_limited_classify
from config import OUTPUT_FOLDER, REPORT_PATH, IMAGE_EXTENSIONS


def sanitize_name(name: str) -> str:
    """Converts a name to a safe filename format."""
    return name.strip().replace(" ", "-").replace("/", "-").replace("\\", "-")


def extract_property_from_filename(filename: str) -> str:
    """
    Extracts property nickname from existing sorted filename.
    Example: Unclassified_1930-Verbena-St,-Denver,-CO_80220_114.jpeg
    Returns: 1930-Verbena-St,-Denver,-CO_80220
    """
    # Remove extension
    stem = Path(filename).stem
    # Split by underscore — format is Room_Property_NNN
    parts = stem.split("_")
    if len(parts) >= 2:
        # Property is everything between first and last underscore segment
        return "_".join(parts[1:-1])
    return "Unknown-Property"


def reclassify_unclassified(dry_run: bool = False):
    """
    Scans the Unclassified output folder, re-classifies each image
    with Gemini Vision, and moves it to the correct room folder.
    """
    unclassified_folder = Path(OUTPUT_FOLDER) / "Unclassified"

    if not unclassified_folder.exists():
        print(f"❌ No Unclassified folder found at: {unclassified_folder}")
        return

    # Get all images in Unclassified folder
    images = [
        f for f in unclassified_folder.iterdir()
        if f.suffix.lower() in IMAGE_EXTENSIONS and not f.name.startswith('.')
    ]

    if not images:
        print("✅ No unclassified images found — you're all good!")
        return

    total = len(images)
    print(f"\n{'='*60}")
    print(f"  🔍 RECLASSIFYING {total} UNCLASSIFIED IMAGES")
    if dry_run:
        print(f"  ⚠️  DRY RUN — No files will be moved")
    print(f"{'='*60}\n")

    # Track results
    results       = []
    moved         = 0
    still_unclear = 0
    errors        = 0

    # Room counters to avoid filename collisions
    room_counters = {}

    for i, image_file in enumerate(sorted(images)):
        print(f"\n[{i+1}/{total}] {image_file.name}")

        # Extract property nickname from existing filename
        property_nick = extract_property_from_filename(image_file.name)

        # Classify with Gemini Vision (rate limited)
        classification = rate_limited_classify(classify_room, str(image_file))
        room       = classification.get("room", "Unclassified")
        confidence = classification.get("confidence", "Low")
        reasoning  = classification.get("reasoning", "")

        print(f"   🏷️  Room:       {room}")
        print(f"   📊 Confidence: {confidence}")
        print(f"   💬 Reasoning:  {reasoning}")

        if room == "Unclassified":
            still_unclear += 1

        # Build new filename and destination
        room_safe     = sanitize_name(room)
        counter_key   = f"{room_safe}_{property_nick}"
        room_counters[counter_key] = room_counters.get(counter_key, 0) + 1
        count         = room_counters[counter_key]
        ext           = image_file.suffix.lower()
        new_filename  = f"{room_safe}_{property_nick}_{count:03d}{ext}"
        dest_folder   = Path(OUTPUT_FOLDER) / room_safe
        dest_path     = dest_folder / new_filename

        if not dry_run:
            try:
                # Create destination folder if needed
                dest_folder.mkdir(parents=True, exist_ok=True)
                # Move file to correct folder
                shutil.move(str(image_file), str(dest_path))
                print(f"   ✅ Moved → {room_safe}/{new_filename}")
                moved += 1
            except Exception as e:
                print(f"   ❌ Error moving file: {e}")
                errors += 1
        else:
            print(f"   📋 Would move → {room_safe}/{new_filename}")

        results.append({
            "original_filename": image_file.name,
            "new_filename":      new_filename,
            "property":          property_nick,
            "room":              room,
            "confidence":        confidence,
            "reasoning":         reasoning,
            "destination":       str(dest_path),
            "status":            "moved" if not dry_run else "dry_run"
        })

    # ── Update CSV Report ────────────────────────────────────
    if not dry_run and results:
        report_path = Path(REPORT_PATH)

        # Load existing report if it exists
        if report_path.exists():
            existing_df = pd.read_csv(report_path)
            new_df      = pd.DataFrame(results)

            # Remove old Unclassified entries for these files
            old_filenames = [r["original_filename"] for r in results]
            existing_df   = existing_df[
                ~existing_df["original_filename"].isin(old_filenames)
            ]

            # Append new classifications
            updated_df = pd.concat([existing_df, new_df], ignore_index=True)
        else:
            updated_df = pd.DataFrame(results)

        updated_df.to_csv(report_path, index=False)
        print(f"\n📊 Report updated: {report_path}")

    # ── Final Summary ────────────────────────────────────────
    print(f"\n{'='*60}")
    print(f"  ✅ RECLASSIFICATION COMPLETE")
    print(f"{'='*60}")
    print(f"  📸 Total processed:      {total}")
    if not dry_run:
        print(f"  ✅ Successfully moved:   {moved}")
        print(f"  ❓ Still unclassified:   {still_unclear}")
        print(f"  ❌ Errors:               {errors}")
    print(f"{'='*60}\n")

    # Room breakdown
    if results:
        df = pd.DataFrame(results)
        summary = df.groupby("room")["new_filename"].count().reset_index()
        summary.columns = ["Room", "Count"]
        summary = summary.sort_values("Count", ascending=False)
        print("📊 Reclassification Breakdown:")
        print(summary.to_string(index=False))


if __name__ == "__main__":
    import sys
    dry_run = "dry" in sys.argv[1:]
    reclassify_unclassified(dry_run=dry_run)
