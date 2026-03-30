# main.py
# ============================================================
# Kavana Ventures Photo Agent — Main Entry Point
# ============================================================
# Features:
#   ✅ Resume from previous run (skips already classified images)
#   ✅ Rate limiting between Gemini API calls
#   ✅ Duplicate detection & deletion
#   ✅ HEIC image support
#   ✅ Dry run mode
#   ✅ Progress saved to JSON after every classification
#   ✅ Full CSV report on completion
# ============================================================

import sys
import json
from pathlib import Path

from tools.local_scraper_tool import (
    scrape_local_properties,
    rate_limited_classify,
    delete_duplicates_from_output
)
from tools.vision_tool import classify_room
from tools.file_tool import rename_and_sort
from config import OUTPUT_FOLDER, REPORT_PATH

# Path to save classification progress (allows resume)
PROGRESS_FILE = "/Users/neversummer74/kavana_photo_agent/output/scrape_progress.json"


# ── Progress Helpers ─────────────────────────────────────────

def load_classification_progress() -> dict:
    """
    Loads previously saved classification results from JSON.
    Returns a dict keyed by file_hash so we can skip
    already-classified images on resume.
    """
    if Path(PROGRESS_FILE).exists():
        try:
            with open(PROGRESS_FILE, "r") as f:
                data = json.load(f)
            already_done = {
                h: v for h, v in data.items() if "room" in v
            }
            if already_done:
                print(f"   ♻️  Found {len(already_done)} previously classified images — skipping those.")
            return data
        except Exception:
            print("   ⚠️  Could not load progress file — starting fresh.")
    return {}


def save_classification_progress(manifest: list):
    """
    Saves the full manifest (including classification results)
    to JSON after every image so we can resume if interrupted.
    """
    Path(PROGRESS_FILE).parent.mkdir(parents=True, exist_ok=True)
    progress = {item["file_hash"]: item for item in manifest}
    with open(PROGRESS_FILE, "w") as f:
        json.dump(progress, f, indent=2)


# ── Main Agent ───────────────────────────────────────────────

def run_photo_agent(dry_run: bool = False, dedupe_only: bool = False):
    """
    Main entry point for the Kavana Ventures Photo Agent.

    Args:
        dry_run:     If True, scans and classifies but does NOT move/rename files
        dedupe_only: If True, ONLY runs duplicate deletion on output folder
    """

    print("\n" + "="*60)
    print("  🏠 KAVANA VENTURES PHOTO AGENT")
    print("="*60)

    if dry_run:
        print("  ⚠️  DRY RUN MODE — No files will be moved or renamed")
        print("="*60)

    # ── DEDUPE ONLY MODE ─────────────────────────────────────
    if dedupe_only:
        print("\n🗑️  Running duplicate deletion on output folder only...\n")
        deleted = delete_duplicates_from_output(OUTPUT_FOLDER, dry_run=dry_run)
        print(f"\n✅ Dedupe complete. {deleted} duplicate(s) removed.")
        return

    # ── STEP 1: Scan Local OneDrive Folder ──────────────────
    print("\n📡 STEP 1: Scanning local OneDrive folders...")
    image_manifest = scrape_local_properties(dry_run=dry_run, resume=True)

    if not image_manifest:
        print("\n❌ No images found. Please check ONEDRIVE_BASE in config.py")
        return

    # ── STEP 2: Load Previous Classification Progress ────────
    print("\n♻️  STEP 2: Checking for previous classification progress...")
    saved_progress = load_classification_progress()

    # Merge saved classifications back into manifest
    for item in image_manifest:
        file_hash = item.get("file_hash")
        if file_hash and file_hash in saved_progress:
            saved = saved_progress[file_hash]
            if "room" in saved:
                item["room"]       = saved["room"]
                item["confidence"] = saved["confidence"]
                item["reasoning"]  = saved["reasoning"]

    # ── STEP 3: Classify Each Image with Gemini Vision ──────
    total      = len(image_manifest)
    classified = sum(1 for i in image_manifest if "room" in i)
    remaining  = total - classified

    print(f"\n🔍 STEP 3: Classifying images with Gemini Vision...")
    print(f"   Total images:       {total}")
    print(f"   Already classified: {classified}")
    print(f"   Remaining:          {remaining}\n")

    for i, item in enumerate(image_manifest):

        # Skip already classified images
        if "room" in item:
            print(f"   [{i+1}/{total}] ⏭️  Skipping (already done): {item['original_filename']}")
            continue

        print(f"\n   [{i+1}/{total}] {item['property_nickname']}")
        print(f"   📸 File: {item['original_filename']}")

        # Rate-limited Gemini Vision call (1 second between calls)
        classification = rate_limited_classify(classify_room, item["local_path"])
        item.update(classification)

        print(f"   🏷️  Room:       {classification['room']}")
        print(f"   📊 Confidence: {classification['confidence']}")
        print(f"   💬 Reasoning:  {classification['reasoning']}")

        # Save progress after every single classification
        # so we can resume exactly where we left off if interrupted
        save_classification_progress(image_manifest)

    # ── STEP 4: Delete Duplicates from Output Folder ────────
    print("\n🗑️  STEP 4: Scanning for duplicates in output folder...")
    delete_duplicates_from_output(OUTPUT_FOLDER, dry_run=dry_run)

    # ── STEP 5: Rename & Organize Files ─────────────────────
    if dry_run:
        print("\n⚠️  DRY RUN — Skipping file rename and organization.")
    else:
        print("\n📁 STEP 5: Renaming and organizing files...")
        report = rename_and_sort(image_manifest)

        # ── DONE ────────────────────────────────────────────
        print("\n" + "="*60)
        print("  ✅ KAVANA PHOTO AGENT COMPLETE!")
        print(f"  📂 Sorted images → {OUTPUT_FOLDER}")
        print(f"  📊 Report        → {REPORT_PATH}")
        print("="*60 + "\n")

        # Room summary table
        print("📊 FINAL ROOM SUMMARY:")
        print("-"*35)
        summary = report.groupby("room")["new_filename"].count().reset_index()
        summary.columns = ["Room", "Photo Count"]
        summary = summary.sort_values("Photo Count", ascending=False)
        print(summary.to_string(index=False))
        print("-"*35)
        print(f"  TOTAL: {summary['Photo Count'].sum()} photos organized")
        print()


# ── Entry Point ──────────────────────────────────────────────

if __name__ == "__main__":
    """
    Run modes:
      python main.py                → Full run (resumes if interrupted)
      python main.py dry            → Dry run (no files moved)
      python main.py dedupe         → Delete duplicates from output only
      python main.py dedupe dry     → Preview duplicates without deleting
    """
    args = sys.argv[1:]

    dry_run     = "dry"    in args
    dedupe_only = "dedupe" in args

    run_photo_agent(dry_run=dry_run, dedupe_only=dedupe_only)