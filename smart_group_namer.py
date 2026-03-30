# smart_group_namer.py
# ============================================================
# Smart Photo Group Namer
# Groups photos by time proximity, uses Gemini to suggest
# descriptive names, lets you approve/edit rapidly
#
# Works on both:
#   - Google Drive personal photos (Sorted Photos/)
#   - OneDrive property photos (Properties/Sorted/)
#
# Usage:
#   python smart_group_namer.py gdrive    ← Personal photos
#   python smart_group_namer.py property  ← Property photos
# ============================================================

import os
import sys
import json
import time
import shutil
from pathlib import Path
from datetime import datetime, timedelta
from collections import defaultdict
from PIL import Image
from google import genai

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:
    pass

from config import GEMINI_API_KEY, GEMINI_MODEL, IMAGE_EXTENSIONS

gemini_client = genai.Client(api_key=GEMINI_API_KEY)

# ── Configuration ────────────────────────────────────────────

# Time window for grouping photos together
GROUP_WINDOW_HOURS = 4      # Photos within 4 hours = same group
MIN_GROUP_SIZE     = 3      # Minimum photos to form a nameable group
MAX_SAMPLE_PHOTOS  = 5      # Max photos to send Gemini per group

GDRIVE_SORTED     = "/Users/neversummer74/Library/CloudStorage/GoogleDrive-phillipgj@gmail.com/My Drive/Sorted Photos"
PROPERTY_SORTED   = "/Users/neversummer74/Library/CloudStorage/OneDrive-KavanaVentures/Properties/Sorted"
PROGRESS_FILE     = "/Users/neversummer74/kavana_photo_agent/output/group_naming_progress.json"


# ── EXIF Date Extraction ─────────────────────────────────────

def get_photo_datetime(img_path: Path) -> datetime:
    """Extracts capture datetime from EXIF or falls back to file mtime."""
    try:
        img  = Image.open(str(img_path))
        exif = img._getexif()
        if exif:
            from PIL.ExifTags import TAGS
            for tag_id, value in exif.items():
                if TAGS.get(tag_id) == "DateTimeOriginal":
                    return datetime.strptime(value, "%Y:%m:%d %H:%M:%S")
    except Exception:
        pass
    # Fallback to file modification time
    return datetime.fromtimestamp(img_path.stat().st_mtime)


# ── Time-Based Grouping ──────────────────────────────────────

def group_photos_by_time(images: list, window_hours: int = GROUP_WINDOW_HOURS) -> list:
    """
    Groups photos that were taken within `window_hours` of each other.
    Returns list of groups, each group is a list of (datetime, path) tuples.
    """
    if not images:
        return []

    # Get datetime for each image
    dated = []
    for img_path in images:
        try:
            dt = get_photo_datetime(img_path)
            dated.append((dt, img_path))
        except Exception:
            continue

    if not dated:
        return []

    # Sort by datetime
    dated.sort(key=lambda x: x[0])

    # Group by time proximity
    groups      = []
    current     = [dated[0]]

    for dt, path in dated[1:]:
        prev_dt  = current[-1][0]
        gap_hrs  = abs((dt - prev_dt).total_seconds() / 3600)

        if gap_hrs <= window_hours:
            current.append((dt, path))
        else:
            if len(current) >= MIN_GROUP_SIZE:
                groups.append(current)
            current = [(dt, path)]

    if len(current) >= MIN_GROUP_SIZE:
        groups.append(current)

    return groups


# ── Gemini Group Analysis ────────────────────────────────────

def analyze_group(group: list, context: str = "personal") -> dict:
    """
    Sends sample photos from a group to Gemini Vision.
    Returns suggested name, description, and key themes.
    """
    # Sample up to MAX_SAMPLE_PHOTOS from the group
    sample_size   = min(MAX_SAMPLE_PHOTOS, len(group))
    step          = max(1, len(group) // sample_size)
    sample_photos = [group[i][1] for i in range(0, len(group), step)][:sample_size]

    start_dt = group[0][0]
    end_dt   = group[-1][0]
    duration = end_dt - start_dt
    hours    = duration.total_seconds() / 3600

    if context == "property":
        prompt = f"""You are analyzing a group of {len(group)} property photos 
taken over {hours:.1f} hours starting {start_dt.strftime('%B %d, %Y')}.

Look at these sample photos and suggest a descriptive folder name.

The name should describe:
- The renovation phase or activity shown
- The specific area or rooms featured
- Any notable work being done

Respond in this EXACT format:
SUGGESTED_NAME: [short descriptive name, 2-4 words, use hyphens]
DESCRIPTION: [one sentence describing what these photos show]
THEMES: [comma-separated list of key themes/rooms/activities]
CONFIDENCE: [High/Medium/Low]"""

    else:
        prompt = f"""You are analyzing a group of {len(group)} personal photos 
taken over {hours:.1f} hours starting {start_dt.strftime('%B %d, %Y')}.

Look at these sample photos and suggest a descriptive album name.

The name should capture:
- The event, activity, or occasion
- The location if identifiable
- The people or subject matter

Respond in this EXACT format:
SUGGESTED_NAME: [short descriptive name, 2-4 words, use hyphens]
DESCRIPTION: [one sentence describing what these photos show]
THEMES: [comma-separated list of key themes]
CONFIDENCE: [High/Medium/Low]"""

    try:
        images   = [Image.open(str(p)) for p in sample_photos]
        contents = [prompt] + images

        response = gemini_client.models.generate_content(
            model=GEMINI_MODEL,
            contents=contents
        )
        text   = response.text.strip()
        result = {
            "suggested_name": "Unknown-Group",
            "description":    "",
            "themes":         "",
            "confidence":     "Low"
        }

        for line in text.split("\n"):
            line = line.strip()
            if line.startswith("SUGGESTED_NAME:"):
                result["suggested_name"] = line.replace("SUGGESTED_NAME:", "").strip()
            elif line.startswith("DESCRIPTION:"):
                result["description"] = line.replace("DESCRIPTION:", "").strip()
            elif line.startswith("THEMES:"):
                result["themes"] = line.replace("THEMES:", "").strip()
            elif line.startswith("CONFIDENCE:"):
                result["confidence"] = line.replace("CONFIDENCE:", "").strip()

        return result

    except Exception as e:
        return {
            "suggested_name": f"Group-{start_dt.strftime('%Y-%m-%d')}",
            "description":    f"Error analyzing group: {e}",
            "themes":         "",
            "confidence":     "Low"
        }


# ── Interactive Naming ───────────────────────────────────────

def prompt_user_for_name(group: list, suggestion: dict, group_num: int, total: int) -> str:
    """
    Shows group info and AI suggestion, gets user input rapidly.
    Returns the final chosen name.
    """
    start_dt = group[0][0]
    end_dt   = group[-1][0]
    count    = len(group)

    print(f"\n{'='*60}")
    print(f"  GROUP {group_num}/{total}")
    print(f"{'='*60}")
    print(f"  📅 Date:     {start_dt.strftime('%B %d, %Y %I:%M %p')}")
    print(f"  ⏱️  Duration: {(end_dt-start_dt).total_seconds()/3600:.1f} hours")
    print(f"  📸 Photos:   {count}")
    print(f"  🎯 Themes:   {suggestion['themes']}")
    print(f"  📝 Summary:  {suggestion['description']}")
    print(f"{'─'*60}")
    print(f"  🤖 AI Suggests: {suggestion['suggested_name']}")
    print(f"     Confidence:  {suggestion['confidence']}")
    print(f"{'─'*60}")
    print(f"  Options:")
    print(f"  [Enter]  → Accept AI suggestion")
    print(f"  [name]   → Type your own name")
    print(f"  [s]      → Skip this group")
    print(f"  [q]      → Quit and save progress")
    print(f"{'─'*60}")

    try:
        user_input = input("  Your choice: ").strip()
    except (EOFError, KeyboardInterrupt):
        return None  # Quit signal

    if user_input.lower() == "q":
        return None  # Quit signal
    elif user_input.lower() == "s":
        return "SKIP"
    elif user_input == "":
        return suggestion["suggested_name"]
    else:
        # Sanitize user input
        clean = user_input.strip().replace(" ", "-").replace("/", "-")
        return clean


# ── Folder Renaming ──────────────────────────────────────────

def rename_group_folder(
    group: list,
    final_name: str,
    base_folder: Path,
    date_prefix: bool = True
) -> bool:
    """
    Creates a named subfolder and moves all group photos into it.
    """
    start_dt = group[0][0]
    date_str = start_dt.strftime("%Y-%m-%d")

    if date_prefix:
        folder_name = f"{date_str}_{final_name}"
    else:
        folder_name = final_name

    dest_folder = base_folder / folder_name
    dest_folder.mkdir(parents=True, exist_ok=True)

    moved = 0
    for dt, img_path in group:
        try:
            dest = dest_folder / img_path.name
            # Handle duplicates
            counter = 1
            while dest.exists():
                dest = dest_folder / f"{img_path.stem}_{counter:03d}{img_path.suffix}"
                counter += 1
            shutil.move(str(img_path), str(dest))
            moved += 1
        except Exception as e:
            print(f"   ⚠️  Could not move {img_path.name}: {e}")

    print(f"   ✅ Created: {folder_name}/ ({moved} photos)")
    return moved > 0


# ── Progress Helpers ─────────────────────────────────────────

def load_progress() -> dict:
    if Path(PROGRESS_FILE).exists():
        try:
            return json.load(open(PROGRESS_FILE))
        except Exception:
            pass
    return {"processed_folders": [], "named_groups": {}}


def save_progress(progress: dict):
    Path(PROGRESS_FILE).parent.mkdir(parents=True, exist_ok=True)
    json.dump(progress, open(PROGRESS_FILE, "w"), indent=2, default=str)


# ── Main Scanner ─────────────────────────────────────────────

def scan_and_name_groups(root_folder: Path, context: str = "personal"):
    """
    Scans a folder tree for photo groups and interactively names them.
    Processes each subfolder INDEPENDENTLY — never mixes folders together.
    """
    print(f"\n{'='*60}")
    print(f"  🧠 SMART PHOTO GROUP NAMER")
    print(f"  📂 Scanning: {root_folder.name}")
    print(f"  ⏱️  Grouping window: {GROUP_WINDOW_HOURS} hours")
    print(f"  📸 Min group size: {MIN_GROUP_SIZE} photos")
    print(f"{'='*60}\n")

    progress = load_progress()

     # Find ALL leaf folders containing actual image files
    leaf_folders = []

    for root, dirs, files in os.walk(root_folder):
        dirs[:] = [d for d in dirs if not d.startswith('.')]
        root_path = Path(root)

        try:
            images_here = [
                f for f in files
                if not f.startswith('.')
                and Path(f).suffix.lower() in IMAGE_EXTENSIONS
            ]
        except Exception:
            continue

        if images_here:
            leaf_folders.append(root_path)

    leaf_folders = sorted(leaf_folders)
    print(f"📂 Found {len(leaf_folders)} folders with photos\n")

    all_groups_found = 0
    all_groups_named = 0

    for folder_idx, current_folder in enumerate(leaf_folders):
        # Show relative path for clarity
        try:
            rel_path = current_folder.relative_to(root_folder)
        except Exception:
            rel_path = current_folder

        # Skip already processed folders
        if str(current_folder) in progress["processed_folders"]:
            print(f"⏭️  Already processed: {rel_path}")
            continue

        print(f"\n[{folder_idx+1}/{len(leaf_folders)}] 📂 {rel_path}")

                # Collect ONLY images directly in this folder (not subfolders)
        try:
            folder_contents = os.listdir(current_folder)
        except FileNotFoundError:
            print(f"   ⚠️  Folder not synced locally — skipping: {rel_path}")
            progress["processed_folders"].append(str(current_folder))
            save_progress(progress)
            continue
        except PermissionError:
            print(f"   ⚠️  Permission denied — skipping: {rel_path}")
            progress["processed_folders"].append(str(current_folder))
            save_progress(progress)
            continue

        images = sorted([
            current_folder / f
            for f in folder_contents
            if not f.startswith('.')
            and (current_folder / f).is_file()
            and Path(f).suffix.lower() in IMAGE_EXTENSIONS
        ])

        if len(images) < MIN_GROUP_SIZE:
            print(f"   ⏭️  Too few photos ({len(images)}) — skipping")
            progress["processed_folders"].append(str(current_folder))
            save_progress(progress)
            continue

        print(f"   Found {len(images)} photos — grouping by time...")

        # Group by time proximity — WITHIN this folder only
        groups = group_photos_by_time(images)

        if not groups:
            print(f"   ⏭️  No time groups found (photos too spread out)")
            progress["processed_folders"].append(str(current_folder))
            save_progress(progress)
            continue

        # If only one group and it contains all photos — treat as one album
        if len(groups) == 1:
            print(f"   📸 All {len(images)} photos form one group")
        else:
            print(f"   Found {len(groups)} distinct time groups\n")

        all_groups_found += len(groups)

        for g_idx, group in enumerate(groups, 1):
            group_key = f"{current_folder}_{group[0][0].isoformat()}"

            # Skip already named groups
            if group_key in progress["named_groups"]:
                print(f"   ⏭️  Group {g_idx} already named: {progress['named_groups'][group_key]}")
                continue

            # Analyze with Gemini
            print(f"\n   🤖 Analyzing group {g_idx}/{len(groups)} ({len(group)} photos)...")
            suggestion = analyze_group(group, context)
            time.sleep(1.0)

            # Get user input
            final_name = prompt_user_for_name(
                group, suggestion,
                g_idx, len(groups)
            )

            # Handle quit signal
            if final_name is None:
                print("\n💾 Progress saved — resume anytime")
                save_progress(progress)
                return

            # Handle skip
            if final_name == "SKIP":
                print(f"   ⏭️  Skipped")
                progress["named_groups"][group_key] = "SKIPPED"
                save_progress(progress)
                continue

            # Create named subfolder and move photos into it
            rename_group_folder(group, final_name, current_folder)
            progress["named_groups"][group_key] = final_name
            save_progress(progress)
            all_groups_named += 1

        # Mark folder as fully processed
        progress["processed_folders"].append(str(current_folder))
        save_progress(progress)

    # Final summary
    print(f"\n{'='*60}")
    print(f"  ✅ GROUP NAMING COMPLETE")
    print(f"{'='*60}")
    print(f"  📂 Folders scanned:  {len(leaf_folders)}")
    print(f"  📸 Groups found:     {all_groups_found}")
    print(f"  ✅ Groups named:     {all_groups_named}")
    print(f"  💾 Progress saved")
    print(f"{'='*60}\n")

    progress = load_progress()

    # Find all category/room subfolders
    subfolders = sorted([
        f for f in root_folder.iterdir()
        if f.is_dir() and not f.name.startswith('.')
    ])

    all_groups_found = 0
    all_groups_named = 0

    for subfolder in subfolders:
        # Skip already processed folders
        if str(subfolder) in progress["processed_folders"]:
            print(f"⏭️  Already processed: {subfolder.name}")
            continue

        print(f"\n📂 Scanning: {subfolder.name}")

        # Collect all images in this subfolder (recursively)
        images = []
        for root, dirs, files in os.walk(subfolder):
            dirs[:] = [d for d in dirs if not d.startswith('.')]
            for f in files:
                fp = Path(root) / f
                if fp.suffix.lower() in IMAGE_EXTENSIONS:
                    images.append(fp)

        if len(images) < MIN_GROUP_SIZE:
            print(f"   ⏭️  Too few photos ({len(images)}) — skipping")
            continue

        print(f"   Found {len(images)} photos — grouping by time...")

        # Group by time proximity
        groups = group_photos_by_time(images)

        if not groups:
            print(f"   ⏭️  No time groups found")
            continue

        print(f"   Found {len(groups)} groups to name\n")
        all_groups_found += len(groups)

        for g_idx, group in enumerate(groups, 1):
            group_key = f"{subfolder.name}_{group[0][0].isoformat()}"

            # Skip already named groups
            if group_key in progress["named_groups"]:
                print(f"   ⏭️  Group {g_idx} already named: {progress['named_groups'][group_key]}")
                continue

            # Analyze with Gemini
            print(f"\n   🤖 Analyzing group {g_idx}/{len(groups)} with Gemini...")
            suggestion = analyze_group(group, context)
            time.sleep(1.0)

            # Get user input
            final_name = prompt_user_for_name(
                group, suggestion,
                g_idx, len(groups)
            )

            # Handle quit signal
            if final_name is None:
                print("\n💾 Progress saved — you can resume later")
                save_progress(progress)
                return

            # Handle skip
            if final_name == "SKIP":
                print(f"   ⏭️  Skipped group {g_idx}")
                progress["named_groups"][group_key] = "SKIPPED"
                save_progress(progress)
                continue

            # Rename/create folder
            rename_group_folder(group, final_name, subfolder)
            progress["named_groups"][group_key] = final_name
            save_progress(progress)
            all_groups_named += 1

        # Mark subfolder as processed
        progress["processed_folders"].append(str(subfolder))
        save_progress(progress)

    # Final summary
    print(f"\n{'='*60}")
    print(f"  ✅ GROUP NAMING COMPLETE")
    print(f"{'='*60}")
    print(f"  📂 Groups found:  {all_groups_found}")
    print(f"  ✅ Groups named:  {all_groups_named}")
    print(f"  💾 Progress saved for future sessions")
    print(f"{'='*60}\n")


# ── Entry Point ──────────────────────────────────────────────

if __name__ == "__main__":
    args = sys.argv[1:]

    if "gdrive" in args:
        root   = Path(GDRIVE_SORTED)
        context = "personal"
    elif "property" in args:
        root   = Path(PROPERTY_SORTED)
        context = "property"
    else:
        print("Usage:")
        print("  python smart_group_namer.py gdrive    ← Personal Google Drive photos")
        print("  python smart_group_namer.py property  ← Property OneDrive photos")
        sys.exit(1)

    if not root.exists():
        print(f"❌ Folder not found: {root}")
        sys.exit(1)

    scan_and_name_groups(root, context)
