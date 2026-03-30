# tools/vision_tool.py
# ============================================================
# Gemini Vision Room Classifier
# Includes HEIC conversion, retry logic, OneDrive sync detection
# ============================================================

import time
import shutil
import tempfile
from pathlib import Path
from PIL import Image
from google import genai
from config import GEMINI_API_KEY, GEMINI_MODEL, ROOM_CATEGORIES

# Register HEIC support if available
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
    HEIC_SUPPORTED = True
except ImportError:
    HEIC_SUPPORTED = False
    print("⚠️  pillow-heif not installed — HEIC files will be converted via fallback")

# Initialize Gemini client
client = genai.Client(api_key=GEMINI_API_KEY)

TEMP_DIR = "/Users/neversummer74/kavana_photo_agent/output/temp_images"


def is_file_available(image_path: str, min_size_bytes: int = 1024) -> bool:
    """Checks if file is actually downloaded and readable."""
    path = Path(image_path)
    try:
        size = path.stat().st_size
        if size < min_size_bytes:
            print(f"   ⚠️  File too small ({size} bytes): {path.name}")
            return False
        return True
    except Exception as e:
        print(f"   ⚠️  Cannot access: {path.name} — {e}")
        return False


def convert_heic_to_jpg(heic_path: str) -> str:
    """
    Converts HEIC to JPG for Gemini compatibility.
    Returns path to converted JPG or None if failed.
    """
    Path(TEMP_DIR).mkdir(parents=True, exist_ok=True)
    heic_file = Path(heic_path)
    jpg_path  = Path(TEMP_DIR) / (heic_file.stem + "_converted.jpg")

    try:
        img = Image.open(heic_path)
        img.save(str(jpg_path), "JPEG", quality=95)
        print(f"   🔄 Converted HEIC → JPG: {heic_file.name}")
        return str(jpg_path)
    except Exception as e:
        print(f"   ⚠️  HEIC conversion failed: {heic_file.name} — {e}")
        return None


def prepare_image(image_path: str) -> tuple:
    """
    Prepares image for Gemini — handles HEIC conversion.
    Returns (prepared_path, is_temp) where is_temp means
    the file should be deleted after use.
    """
    ext = Path(image_path).suffix.lower()

    if ext in {".heic", ".heif"}:
        if HEIC_SUPPORTED:
            # pillow-heif registered — PIL can open directly
            return image_path, False
        else:
            # Try manual conversion
            converted = convert_heic_to_jpg(image_path)
            if converted:
                return converted, True
            return None, False

    return image_path, False


def classify_room(image_path: str, retries: int = 3) -> dict:
    """
    Classifies a room image using Gemini Vision.
    Handles HEIC files, retries, and OneDrive sync issues.
    """
    if not is_file_available(image_path):
        return {
            "room":       "Unclassified",
            "confidence": "Low",
            "reasoning":  "File not available or too small"
        }

    # Prepare image (handle HEIC)
    prepared_path, is_temp = prepare_image(image_path)
    if not prepared_path:
        return {
            "room":       "Unclassified",
            "confidence": "Low",
            "reasoning":  "Could not prepare image for classification"
        }

    categories_str = ", ".join(ROOM_CATEGORIES)
    prompt = f"""You are a real estate photo classifier for a property investor.
Analyze this property photo and identify what room or area it shows.

CATEGORY GUIDELINES:
- Kitchen: countertops, cabinets, appliances, sink
- Living Room: sofas, TV area, main gathering space
- Bedroom: beds, closets, sleeping area
- Bathroom: toilet, sink, shower, tub
- Dining Room: dining table, chairs
- Office: desk, office furniture, workspace
- Garage: car storage, garage door, workshop
- Basement: unfinished lower level, storage below grade
- Laundry Room: washer, dryer, utility sink
- Exterior: outside of building, front/back of house, yard
- Backyard: outdoor space behind property
- Hallway: corridors, stairs, entryways
- Construction: demo in progress, unfinished renovation, exposed framing/drywall/subfloor
- Documents: paperwork, permits, inspection reports, contracts, photos of documents
- Utility: mechanical room, HVAC equipment, water heater, electrical panel, boiler

Choose ONLY from: {categories_str}

Respond in this EXACT format:
ROOM: [category name]
CONFIDENCE: [High / Medium / Low]
REASONING: [one sentence explanation]

If genuinely unclear, use "Unclassified"."""

    try:
        for attempt in range(1, retries + 1):
            try:
                img      = Image.open(prepared_path)
                response = client.models.generate_content(
                    model=GEMINI_MODEL,
                    contents=[prompt, img]
                )
                text   = response.text.strip()
                result = {
                    "room":       "Unclassified",
                    "confidence": "Low",
                    "reasoning":  "Could not parse response"
                }

                for line in text.split("\n"):
                    line = line.strip()
                    if line.startswith("ROOM:"):
                        result["room"] = line.replace("ROOM:", "").strip()
                    elif line.startswith("CONFIDENCE:"):
                        result["confidence"] = line.replace("CONFIDENCE:", "").strip()
                    elif line.startswith("REASONING:"):
                        result["reasoning"] = line.replace("REASONING:", "").strip()

                if result["room"] not in ROOM_CATEGORIES:
                    print(f"   ⚠️  Unknown label '{result['room']}' — marking Unclassified")
                    result["room"] = "Unclassified"

                return result

            except Exception as e:
                print(f"   ⚠️  Gemini attempt {attempt}/{retries}: {e}")
                if attempt < retries:
                    wait = attempt * 3
                    print(f"   ⏳ Retrying in {wait}s...")
                    time.sleep(wait)

        return {
            "room":       "Unclassified",
            "confidence": "Low",
            "reasoning":  f"Gemini failed after {retries} attempts"
        }

    finally:
        # Clean up temp converted file if created
        if is_temp and prepared_path and Path(prepared_path).exists():
            try:
                Path(prepared_path).unlink()
            except Exception:
                pass


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        print(f"\nTesting: {sys.argv[1]}")
        result = classify_room(sys.argv[1])
        print(f"Result: {result}")
    else:
        print("Usage: python -m tools.vision_tool /path/to/image.jpg")