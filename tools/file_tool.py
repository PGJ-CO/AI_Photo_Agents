# tools/file_tool.py
# ============================================================
# Renames and organizes images into sorted folders
# Handles OneDrive sync timeouts gracefully
# ============================================================

import os
import shutil
import time
from pathlib import Path
import pandas as pd
from config import OUTPUT_FOLDER, REPORT_PATH


def sanitize_name(name: str) -> str:
    """Converts a name to a safe filename format."""
    return name.strip().replace(" ", "-").replace("/", "-").replace("\\", "-")


def safe_copy(src: str, dst: str, retries: int = 3, timeout_wait: int = 10) -> bool:
    """
    Copies a file with retry logic for OneDrive timeout errors.
    Returns True if successful, False if all retries failed.
    """
    for attempt in range(1, retries + 1):
        try:
            shutil.copy2(src, dst)
            return True
        except TimeoutError as e:
            print(f"   ⏳ OneDrive timeout on attempt {attempt}/{retries}: {Path(src).name}")
            print(f"      File may not be fully synced. Waiting {timeout_wait}s...")
            if attempt < retries:
                time.sleep(timeout_wait)
            else:
                print(f"   ❌ Skipping file after {retries} failed attempts: {Path(src).name}")
                return False
        except FileNotFoundError:
            print(f"   ❌ File not found (OneDrive placeholder?): {Path(src).name}")
            return False
        except Exception as e:
            print(f"   ❌ Unexpected error copying {Path(src).name}: {e}")
            return False
    return False


def rename_and_sort(image_manifest: list) -> pd.DataFrame:
    """
    Takes the full image manifest (with room classifications added)
    and renames + copies each file into the correct sorted folder.
    Skips files that fail to copy (e.g. unsynced OneDrive files).
    """
    report_rows  = []
    skipped_rows = []
    room_counters = {}

    for item in image_manifest:
        room          = sanitize_name(item.get("room", "Unclassified"))
        property_nick = sanitize_name(item.get("property_nickname", "Unknown-Property"))
        original_path = Path(item["local_path"])
        ext           = original_path.suffix.lower()
        confidence    = item.get("confidence", "Low")
        reasoning     = item.get("reasoning", "")

        # Create output subfolder for this room
        dest_folder = Path(OUTPUT_FOLDER) / room
        dest_folder.mkdir(parents=True, exist_ok=True)

        # Handle duplicate filenames with counter
        counter_key = f"{room}_{property_nick}"
        room_counters[counter_key] = room_counters.get(counter_key, 0) + 1
        count = room_counters[counter_key]

        new_filename = f"{room}_{property_nick}_{count:03d}{ext}"
        dest_path    = dest_folder / new_filename

        # Attempt to copy with retry logic
        success = safe_copy(str(original_path), str(dest_path))

        if success:
            print(f"   ✅ {item['original_filename']} → {new_filename}")
            report_rows.append({
                "original_filename": item["original_filename"],
                "new_filename":      new_filename,
                "property":          property_nick,
                "room":              room,
                "confidence":        confidence,
                "reasoning":         reasoning,
                "destination":       str(dest_path),
                "status":            "success"
            })
        else:
            print(f"   ⚠️  Skipped (OneDrive not synced): {item['original_filename']}")
            skipped_rows.append({
                "original_filename": item["original_filename"],
                "new_filename":      new_filename,
                "property":          property_nick,
                "room":              room,
                "confidence":        confidence,
                "reasoning":         reasoning,
                "destination":       str(dest_path),
                "status":            "skipped_timeout"
            })

    # Combine successful and skipped into one report
    all_rows   = report_rows + skipped_rows
    report_df  = pd.DataFrame(all_rows)

    # Save CSV report
    Path(REPORT_PATH).parent.mkdir(parents=True, exist_ok=True)
    report_df.to_csv(REPORT_PATH, index=False)

    print(f"\n📊 Report saved: {REPORT_PATH}")
    print(f"✅ Successfully organized: {len(report_rows)} files")
    if skipped_rows:
        print(f"⚠️  Skipped (OneDrive sync issues): {len(skipped_rows)} files")
        print(f"   Tip: Make sure OneDrive is fully synced and re-run to catch skipped files.")

    return report_df