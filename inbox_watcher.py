# inbox_watcher.py
# ============================================================
# Kavana Ventures — Inbox Watcher
# Monitors PROPERTY_PHOTO_INBOX (OneDrive) and
# PERSONAL_PHOTO_INBOX (Google Drive) for new photos
# Automatically classifies and organizes them
# ============================================================

import os
import sys
import json
import time
import shutil
from pathlib import Path
from PIL import Image
from google import genai

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:
    pass

from config import (
    GEMINI_API_KEY, GEMINI_MODEL,
    PROPERTY_PHOTO_INBOX, ONEDRIVE_SORTED_ROOT,
    IMAGE_EXTENSIONS, ROOM_CATEGORIES
)
from tools.phase_detector import detect_phase

gemini_client = genai.Client(api_key=GEMINI_API_KEY)

INBOX_PROGRESS = "/Users/neversummer74/kavana_photo_agent/output/inbox_progress.json"


# ── Property Name Extraction ─────────────────────────────────

def extract_property_from_inbox(image_path: Path) -> str:
    """
    Extracts property name from inbox subfolder structure.
    Expected: PROPERTY_PHOTO_INBOX/[Property Name]/photo.jpg
    Falls back to 'Unknown-Property' if flat structure.
    """
    inbox = Path(PROPERTY_PHOTO_INBOX)
    try:
        rel   = image_path.relative_to(inbox)
        parts = rel.parts
        if len(parts) >= 2:
            return parts[0]  # Subfolder = property name
    except Exception:
        pass
    return "Unknown-Property"


# ── Room Classification ──────────────────────────────────────

def classify_room_local(image_path: str) -> dict:
    """Classifies room using Gemini Vision."""
    categories_str = ", ".join(ROOM_CATEGORIES)
    prompt = f"""You are a real estate photo classifier.
Identify the room or area shown in this property photo.

CATEGORY GUIDELINES:
- Kitchen: countertops, cabinets, appliances
- Living Room: sofas, TV area, main gathering space
- Bedroom: beds, closets, sleeping area
- Bathroom: toilet, sink, shower, tub
- Dining Room: dining table, chairs
- Office: desk, workspace
- Garage: car storage, garage door
- Basement: lower level, below grade
- Laundry Room: washer, dryer
- Exterior: outside of building
- Backyard: outdoor space behind property
- Hallway: corridors, stairs, entryways
- Construction: demo/renovation in progress
- Documents: paperwork, permits, contracts
- Utility: HVAC, water heater, electrical panel

Choose ONLY from: {categories_str}

Respond in EXACT format:
ROOM: [category]
CONFIDENCE: [High/Medium/Low]
REASONING: [one sentence]"""

    try:
        img      = Image.open(image_path)
        response = gemini_client.models.generate_content(
            model=GEMINI_MODEL,
            contents=[prompt, img]
        )
        text   = response.text.strip()
        result = {"room": "Unclassified", "confidence": "Low", "reasoning": ""}

        for line in text.split("\n"):
            line = line.strip()
            if line.startswith("ROOM:"):
                result["room"] = line.replace("ROOM:", "").strip()
            elif line.startswith("CONFIDENCE:"):
                result["confidence"] = line.replace("CONFIDENCE:", "").strip()
            elif line.startswith("REASONING:"):
                result["reasoning"] = line.replace("REASONING:", "").strip()

        if result["room"] not in ROOM_CATEGORIES:
            result["room"] = "Unclassified"
        return result

    except Exception as e:
        return {"room": "Unclassified", "confidence": "Low", "reasoning": str(e)}


# ── File Organizer ───────────────────────────────────────────

def sanitize(name: str) -> str:
    return name.strip().replace("/", "-").replace("\\", "-")


def organize_property_photo(image_path: Path, property_name: str, room: str, phase: str):
    """
    Moves photo to:
    Sorted/[Property]/Photos/[Room]/[Phase]/filename
    """
    prop_clean  = sanitize(property_name)
    room_clean  = sanitize(room)
    phase_clean = sanitize(phase)

    dest_folder = (
        Path(ONEDRIVE_SORTED_ROOT) /
        prop_clean /
        "Photos" /
        room_clean /
        phase_clean
    )
    dest_folder.mkdir(parents=True, exist_ok=True)

    dest_path = dest_folder / image_path.name

    # Handle duplicate filenames
    counter = 1
    while dest_path.exists():
        stem     = image_path.stem
        ext      = image_path.suffix
        dest_path = dest_folder / f"{stem}_{counter:03d}{ext}"
        counter  += 1

    shutil.move(str(image_path), str(dest_path))
    print(f"   ✅ Moved → {prop_clean}/Photos/{room_clean}/{phase_clean}/{dest_path.name}")
    return str(dest_path)


# ── Load/Save Progress ───────────────────────────────────────

def load_inbox_progress() -> set:
    if Path(INBOX_PROGRESS).exists():
        try:
            data = json.load(open(INBOX_PROGRESS))
            return set(data.get("processed", []))
        except Exception:
            pass
    return set()


def save_inbox_progress(processed: set):
    Path(INBOX_PROGRESS).parent.mkdir(parents=True, exist_ok=True)
    json.dump({"processed": list(processed)}, open(INBOX_PROGRESS, "w"), indent=2)


# ── Main Inbox Processor ─────────────────────────────────────

def process_property_inbox():
    """
    Scans PROPERTY_PHOTO_INBOX for new photos.
    Classifies room + phase, moves to correct property folder.
    """
    inbox = Path(PROPERTY_PHOTO_INBOX)

    if not inbox.exists():
        print(f"📭 Creating inbox folder: {PROPERTY_PHOTO_INBOX}")
        inbox.mkdir(parents=True, exist_ok=True)
        return

    # Find all images in inbox
    images = []
    for root, dirs, files in os.walk(inbox):
        dirs[:] = [d for d in dirs if not d.startswith('.')]
        for f in files:
            if not f.startswith('.') and Path(f).suffix.lower() in IMAGE_EXTENSIONS:
                images.append(Path(root) / f)

    if not images:
        print("📭 PROPERTY_PHOTO_INBOX is empty — nothing to process")
        return

    processed = load_inbox_progress()
    new_images = [img for img in images if str(img) not in processed]

    print(f"\n{'='*60}")
    print(f"  📬 PROPERTY PHOTO INBOX PROCESSOR")
    print(f"{'='*60}")
    print(f"  Found {len(images)} total | {len(new_images)} new to process\n")

    for i, image_path in enumerate(new_images):
        print(f"\n[{i+1}/{len(new_images)}] {image_path.name}")

        property_name = extract_property_from_inbox(image_path)
        print(f"   🏠 Property: {property_name}")

        # Classify room
        result = classify_room_local(str(image_path))
        room   = result["room"]
        print(f"   🏷️  Room: {room} ({result['confidence']})")

        # Detect phase
        phase = detect_phase(str(image_path), room)
        print(f"   📅 Phase: {phase}")

        # Move to correct location
        organize_property_photo(image_path, property_name, room, phase)

        # Mark as processed
        processed.add(str(image_path))
        save_inbox_progress(processed)

        time.sleep(1.0)  # Rate limit

    print(f"\n{'='*60}")
    print(f"  ✅ INBOX PROCESSING COMPLETE")
    print(f"  📸 Processed: {len(new_images)} new photos")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    process_property_inbox()
