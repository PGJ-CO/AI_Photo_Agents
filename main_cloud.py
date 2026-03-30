# main_cloud.py
# ============================================================
# Kavana Ventures Photo Agent — Cloud Streaming Version
# Streams one photo at a time from OneDrive cloud
# No bulk local storage needed
# ============================================================

import sys
import json
import time
import requests
import msal
import hashlib
import shutil
import pandas as pd
from pathlib import Path

# ── HEIC Support — Register BEFORE any PIL imports ───────────
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
    HEIC_SUPPORTED = True
except ImportError:
    HEIC_SUPPORTED = False
    print("⚠️  pillow-heif not installed — HEIC files will fail")

from PIL import Image
from google import genai
from config import (
    CLIENT_ID, TENANT_ID, GEMINI_API_KEY, GEMINI_MODEL,
    OUTPUT_FOLDER, REPORT_PATH, IMAGE_EXTENSIONS,
    ROOM_CATEGORIES, ONEDRIVE_CLOUD_ROOT
)

# ── Constants ────────────────────────────────────────────────
GRAPH_URL      = "https://graph.microsoft.com/v1.0"
SCOPES         = ["https://graph.microsoft.com/Files.Read.All"]
TEMP_DIR       = "/Users/neversummer74/kavana_photo_agent/output/temp_stream"
TOKEN_CACHE    = "/Users/neversummer74/kavana_photo_agent/output/.token_cache.json"
PROGRESS_FILE  = "/Users/neversummer74/kavana_photo_agent/output/cloud_progress.json"
RATE_LIMIT_SEC = 1.0

# ── Gemini Client ────────────────────────────────────────────
gemini_client = genai.Client(api_key=GEMINI_API_KEY)


# ── Authentication ───────────────────────────────────────────

def get_access_token() -> str:
    cache = msal.SerializableTokenCache()
    if Path(TOKEN_CACHE).exists():
        try:
            cache.deserialize(open(TOKEN_CACHE, "r").read())
        except Exception:
            pass

    app = msal.PublicClientApplication(
        client_id=CLIENT_ID,
        authority=f"https://login.microsoftonline.com/{TENANT_ID}",
        token_cache=cache
    )

    # Try silent auth first (cached token)
    accounts = app.get_accounts()
    if accounts:
        result = app.acquire_token_silent(SCOPES, account=accounts[0])
        if result and "access_token" in result:
            Path(TOKEN_CACHE).parent.mkdir(parents=True, exist_ok=True)
            open(TOKEN_CACHE, "w").write(cache.serialize())
            print("✅ Using cached Microsoft token")
            return result["access_token"]

    # Device code flow
    flow = app.initiate_device_flow(scopes=SCOPES)

    # Debug: print full flow response if message missing
    if "message" not in flow:
        print(f"⚠️  Auth flow response: {flow}")
        if "error" in flow:
            raise Exception(f"❌ Auth flow error: {flow.get('error')}: {flow.get('error_description')}")
        raise Exception(f"❌ Unexpected auth flow response: {flow}")

    print("\n" + "="*60)
    print("🔐 Microsoft Login Required (one time only)")
    print(flow["message"])
    print("="*60 + "\n")

    result = app.acquire_token_by_device_flow(flow)

    if "access_token" in result:
        Path(TOKEN_CACHE).parent.mkdir(parents=True, exist_ok=True)
        open(TOKEN_CACHE, "w").write(cache.serialize())
        print("✅ Successfully authenticated with OneDrive!")
        return result["access_token"]
    else:
        raise Exception(f"❌ Auth failed: {result.get('error_description', result)}")

# ── Cloud File Listing ───────────────────────────────────────

def list_all_cloud_images(token: str) -> list:
    """
    Recursively lists all image files under ONEDRIVE_CLOUD_ROOT.
    Returns metadata only — no downloads yet.
    """
    headers    = {"Authorization": f"Bearer {token}"}
    all_images = []

    def walk_folder(folder_path: str, depth_parts: list):
        url = f"{GRAPH_URL}/me/drive/root:/{folder_path}:/children"

        while url:
            try:
                resp = requests.get(url, headers=headers, timeout=30)
                resp.raise_for_status()
                data = resp.json()
            except Exception as e:
                print(f"   ⚠️  Error listing folder {folder_path}: {e}")
                return

            for item in data.get("value", []):
                if "folder" in item:
                    sub_path  = f"{folder_path}/{item['name']}"
                    new_parts = depth_parts + [item["name"]]
                    walk_folder(sub_path, new_parts)

                elif "file" in item:
                    name = item["name"]
                    ext  = Path(name).suffix.lower()
                    if ext not in IMAGE_EXTENSIONS:
                        continue

                    # Extract category and property from path depth
                    # Structure: Properties/Closed/[Category]/[Property]/...
                    category      = depth_parts[0] if len(depth_parts) >= 1 else "Unknown"
                    property_nick = depth_parts[1] if len(depth_parts) >= 2 else "Unknown"

                    all_images.append({
                        "item_id":           item["id"],
                        "original_filename": name,
                        "property_nickname": property_nick,
                        "category":          category,
                        "download_url":      item.get("@microsoft.graph.downloadUrl", ""),
                        "size_bytes":        item.get("size", 0),
                        "cloud_path":        f"{folder_path}/{name}"
                    })

            url = data.get("@odata.nextLink")

    print(f"\n🔍 Scanning OneDrive: {ONEDRIVE_CLOUD_ROOT}")
    walk_folder(ONEDRIVE_CLOUD_ROOT, [])

    print(f"✅ Found {len(all_images)} images in OneDrive cloud\n")

    # Show breakdown by property
    from collections import Counter
    by_prop = Counter(img["property_nickname"] for img in all_images)
    print("📂 Images per property:")
    for prop, count in sorted(by_prop.items()):
        print(f"   • {prop}: {count}")

    return all_images


# ── Download One Image Temporarily ──────────────────────────

def download_temp(item: dict, token: str) -> str:
    """
    Downloads one image directly via Graph API content endpoint.
    Uses item_id — never uses pre-signed URLs that expire.
    Retries up to 3 times with token-aware error handling.
    """
    Path(TEMP_DIR).mkdir(parents=True, exist_ok=True)
    filename   = item["original_filename"]
    local_path = Path(TEMP_DIR) / filename
    item_id    = item.get("item_id")

    if not item_id:
        print(f"   ❌ No item_id for {filename}")
        return None

    # Always use Graph API content endpoint — never pre-signed URLs
    content_url = f"{GRAPH_URL}/me/drive/items/{item_id}/content"

    for attempt in range(1, 4):
        try:
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept":        "*/*"
            }
            resp = requests.get(
                content_url,
                headers=headers,
                timeout=120,
                allow_redirects=True,
                stream=True
            )

            if resp.status_code == 401:
                print(f"   🔄 401 on attempt {attempt} — token may be stale")
                if attempt < 3:
                    time.sleep(5)
                    continue
                else:
                    print(f"   ❌ Token refresh needed — will retry next run")
                    return None

            resp.raise_for_status()

            with open(local_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)

            # Verify file was actually written
            if local_path.stat().st_size < 1024:
                print(f"   ⚠️  File too small after download: {filename}")
                if local_path.exists():
                    local_path.unlink()
                return None

            return str(local_path)

        except requests.exceptions.Timeout:
            print(f"   ⏳ Timeout on attempt {attempt}/3 for {filename}")
            if attempt < 3:
                time.sleep(10)
        except Exception as e:
            print(f"   ❌ Download error attempt {attempt}/3: {filename} — {e}")
            if attempt < 3:
                time.sleep(5)

    return None


def delete_temp(local_path: str):
    """Deletes temp file immediately after classification."""
    try:
        if local_path and Path(local_path).exists():
            Path(local_path).unlink()
    except Exception:
        pass


# ── Gemini Vision Classification ─────────────────────────────

def classify_room(local_path: str, retries: int = 3) -> dict:
    """
    Classifies a room image using Gemini Vision.
    Handles HEIC conversion automatically.
    """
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
- Documents: paperwork, permits, inspection reports, contracts
- Utility: mechanical room, HVAC, water heater, electrical panel

Choose ONLY from: {categories_str}

Respond in this EXACT format:
ROOM: [category name]
CONFIDENCE: [High / Medium / Low]
REASONING: [one sentence explanation]

If genuinely unclear, use "Unclassified"."""

    # ── Handle HEIC conversion ───────────────────────────────
    ext           = Path(local_path).suffix.lower()
    converted_path = None

    if ext in {".heic", ".heif"}:
        try:
            # Try opening directly first (works if pillow-heif registered)
            test_img = Image.open(local_path)
            test_img.verify()
            working_path = local_path
        except Exception:
            # Convert to JPG manually
            try:
                converted_path = local_path.replace(ext, "_converted.jpg")
                img = Image.open(local_path)
                img.save(converted_path, "JPEG", quality=95)
                working_path = converted_path
                print(f"   🔄 Converted HEIC → JPG for classification")
            except Exception as conv_err:
                print(f"   ❌ HEIC conversion failed: {conv_err}")
                return {
                    "room":       "Unclassified",
                    "confidence": "Low",
                    "reasoning":  "HEIC file could not be converted"
                }
    else:
        working_path = local_path

    # ── Classify with Gemini ─────────────────────────────────
    try:
        for attempt in range(1, retries + 1):
            try:
                img      = Image.open(working_path)
                response = gemini_client.models.generate_content(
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
            "reasoning":  "Gemini failed after all retries"
        }

    finally:
        # Clean up converted temp file
        if converted_path and Path(converted_path).exists():
            try:
                Path(converted_path).unlink()
            except Exception:
                pass


# ── File Organizer ───────────────────────────────────────────

def sanitize_name(name: str) -> str:
    return name.strip().replace(" ", "-").replace("/", "-").replace("\\", "-")


def organize_and_rename(manifest: list) -> pd.DataFrame:
    """Copies classified images into sorted room folders with new names."""
    rows          = []
    room_counters = {}

    for item in manifest:
        if not item.get("local_path") or not Path(item["local_path"]).exists():
            continue

               # ── Build property-based folder structure ────────────
        room          = sanitize_name(result["room"])
        property_nick = sanitize_name(item["property_nickname"])
        ext           = Path(local_path).suffix.lower()

        # Detect renovation phase
        from tools.phase_detector import detect_phase
        phase = detect_phase(local_path, result["room"])

        # Structure: Sorted/[Property]/Photos/[Room]/[Phase]/
        dest_folder = (
            Path(OUTPUT_FOLDER) /
            property_nick /
            "Photos" /
            room /
            phase
        )
        dest_folder.mkdir(parents=True, exist_ok=True)

        # Counter for unique filenames within this property/room/phase
        counter_key         = f"{property_nick}_{room}_{phase}"
        count_key           = f"_count_{counter_key}"
        progress[count_key] = progress.get(count_key, 0) + 1
        count               = progress[count_key]
        new_filename        = f"{room}_{property_nick}_{phase}_{count:03d}{ext}"
        dest_path           = dest_folder / new_filename

        try:
            shutil.copy2(item["local_path"], str(dest_path))
            rows.append({
                "original_filename": item["original_filename"],
                "new_filename":      new_filename,
                "property":          property_nick,
                "room":              room,
                "confidence":        item.get("confidence", ""),
                "reasoning":         item.get("reasoning", ""),
                "destination":       str(dest_path),
                "status":            "success"
            })
        except Exception as e:
            print(f"   ❌ Could not save {new_filename}: {e}")

    df = pd.DataFrame(rows)
    Path(REPORT_PATH).parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(REPORT_PATH, index=False)
    return df


# ── Progress Helpers ─────────────────────────────────────────

def load_progress() -> dict:
    if Path(PROGRESS_FILE).exists():
        try:
            with open(PROGRESS_FILE, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_progress(progress: dict):
    Path(PROGRESS_FILE).parent.mkdir(parents=True, exist_ok=True)
    with open(PROGRESS_FILE, "w") as f:
        json.dump(progress, f, indent=2)


# ── Main Entry Point ─────────────────────────────────────────

def run_cloud_agent():
    print("\n" + "="*60)
    print("  🏠 KAVANA VENTURES — CLOUD STREAMING PHOTO AGENT")
    print("  💾 No bulk local storage needed")
    print("="*60)

    # STEP 1: Authenticate
    print("\n🔐 STEP 1: Connecting to Microsoft OneDrive...")
    token = get_access_token()

    # STEP 2: List all cloud images
    print("\n📡 STEP 2: Listing all cloud images...")
    image_manifest = list_all_cloud_images(token)

    if not image_manifest:
        print("❌ No images found. Check ONEDRIVE_CLOUD_ROOT in config.py")
        return

    # STEP 3: Load previous progress
    progress  = load_progress()
    total     = len(image_manifest)
    done      = len(progress)
    remaining = total - done

    print(f"\n📊 Progress:")
    print(f"   Total:      {total}")
    print(f"   Done:       {done}")
    print(f"   Remaining:  {remaining}")

            # STEP 4: Stream, classify, delete — one at a time
    print(f"\n🔍 STEP 3: Streaming & classifying images...")
    Path(TEMP_DIR).mkdir(parents=True, exist_ok=True)

    classified  = []
    token_time  = time.time()

    for i, item in enumerate(image_manifest):
        item_id  = item["item_id"]
        filename = item["original_filename"]

        # Skip already successfully processed
        if item_id in progress and progress[item_id].get("new_filename"):
            classified.append(progress[item_id])
            print(f"   [{i+1}/{total}] ⏭️  {filename}")
            continue

        print(f"\n   [{i+1}/{total}] {item['property_nickname']} → {filename}")

        # Proactively refresh token every 45 minutes
        elapsed = time.time() - token_time
        if elapsed > 2700:
            print(f"\n   🔄 Proactively refreshing Microsoft token...")
            try:
                token      = get_access_token()
                token_time = time.time()
                print(f"   ✅ Token refreshed successfully\n")
            except Exception as e:
                print(f"   ⚠️  Token refresh failed: {e} — continuing with existing token")

        # Download using Graph API content endpoint (not pre-signed URL)
        local_path = download_temp(item, token)

        if not local_path:
            print(f"   ❌ Skipping — download failed after retries")
            # Mark as failed but don't save to progress
            # so it gets retried on next run
            classified.append({**item, "new_filename": None})
            continue

        item["local_path"] = local_path

        # Classify with Gemini
        result = classify_room(local_path)
        item.update(result)
        print(f"   🏷️  {result['room']} ({result['confidence']})")

        # Save organized copy BEFORE deleting temp
        room          = sanitize_name(result["room"])
        property_nick = sanitize_name(item["property_nickname"])
        ext           = Path(local_path).suffix.lower()
        dest_folder   = Path(OUTPUT_FOLDER) / room
        dest_folder.mkdir(parents=True, exist_ok=True)

        counter_key         = f"{room}_{property_nick}"
        count_key           = f"_count_{counter_key}"
        progress[count_key] = progress.get(count_key, 0) + 1
        count               = progress[count_key]
        new_filename        = f"{room}_{property_nick}_{count:03d}{ext}"
        dest_path           = dest_folder / new_filename

        try:
            shutil.copy2(local_path, str(dest_path))
            item["new_filename"] = new_filename
            item["dest_path"]    = str(dest_path)
            print(f"   💾 Saved → {room}/{new_filename}")
        except Exception as e:
            print(f"   ❌ Save error: {e}")
            item["new_filename"] = None

        # Delete temp immediately
        delete_temp(local_path)

        # Rate limit
        time.sleep(RATE_LIMIT_SEC)

        # Only save to progress if successfully processed
        if item.get("new_filename"):
            progress[item_id] = item
            save_progress(progress)

        classified.append(item)
    # STEP 5: Generate report
    print(f"\n📊 STEP 4: Generating report...")
    rows = []
    for item in classified:
        if item.get("new_filename"):
            rows.append({
                "original_filename": item.get("original_filename", ""),
                "new_filename":      item.get("new_filename", ""),
                "property":          item.get("property_nickname", ""),
                "room":              item.get("room", "Unclassified"),
                "confidence":        item.get("confidence", ""),
                "reasoning":         item.get("reasoning", ""),
                "status":            "success"
            })

    if rows:
        df = pd.DataFrame(rows)
        Path(REPORT_PATH).parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(REPORT_PATH, index=False)

        print(f"\n{'='*60}")
        print(f"  ✅ CLOUD AGENT COMPLETE!")
        print(f"  📂 Sorted → {OUTPUT_FOLDER}")
        print(f"  📊 Report → {REPORT_PATH}")
        print(f"{'='*60}\n")

        summary = df.groupby("room")["new_filename"].count().reset_index()
        summary.columns = ["Room", "Photo Count"]
        summary = summary.sort_values("Photo Count", ascending=False)
        print(summary.to_string(index=False))
        print(f"\n  TOTAL: {summary['Photo Count'].sum()} photos organized")


if __name__ == "__main__":
    run_cloud_agent()
