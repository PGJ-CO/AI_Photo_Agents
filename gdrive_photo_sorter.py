# gdrive_photo_sorter.py
# ============================================================
# Google Drive Smart Personal Photo Sorter — v3
# Phillip Jacobson
#
# FOLDER LOGIC:
#
# Single-Person → People/YYYY-MM/
# Multiple-People:
#   → if sports context → Sports/[Sport]/YYYY-MM/
#   → if vacation context → Vacations/YYYY-MM_Vacation/
#   → otherwise → Family/YYYY-MM/
#
# Landscape/Building/Mixed-People-Landscape/Mixed-People-Building:
#   → if within 72hrs of people photos → Vacations/
#   → if within 12hrs of sports photos → Sports/[Sport]/
#   → otherwise → Landscape/ or Buildings/ or Architecture-Misc/
#
# Cars → Cars/YYYY/
# Animal → Animals/YYYY-MM/
# Unclassified → Unclassified/
#
# Originals are MOVED to new structure
# Full resume capability — picks up where it left off
# ============================================================

import os
import sys
import json
import time
import shutil
import pandas as pd
from pathlib import Path
from datetime import datetime, timedelta
from collections import defaultdict
from PIL import Image
from google import genai
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaFileUpload
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
import io

# ── HEIC Support ─────────────────────────────────────────────
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:
    pass

from config_gdrive import (
    GOOGLE_CREDENTIALS_FILE, GOOGLE_TOKEN_FILE,
    GEMINI_API_KEY, GEMINI_MODEL,
    GDRIVE_SOURCE_FOLDER, GDRIVE_OUTPUT_FOLDER,
    TEMP_DIR, PROGRESS_FILE, REPORT_PATH,
    IMAGE_EXTENSIONS, MIME_TYPES,
    PHOTO_CATEGORIES, RATE_LIMIT_SEC,
    VACATION_THRESHOLD_HOURS, SPORTS_WINDOW_HOURS,
    SPORTS_KEYWORDS
)

# Google Drive API scopes
SCOPES = ["https://www.googleapis.com/auth/drive"]

# Initialize Gemini
gemini_client = genai.Client(api_key=GEMINI_API_KEY)


# ── Authentication ───────────────────────────────────────────

def get_drive_service():
    """Authenticates with Google Drive using OAuth2."""
    creds = None
    if Path(GOOGLE_TOKEN_FILE).exists():
        creds = Credentials.from_authorized_user_file(GOOGLE_TOKEN_FILE, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            print("🔄 Refreshing Google token...")
            creds.refresh(Request())
        else:
            print("\n" + "="*60)
            print("🔐 Google Drive Login Required (one time only)")
            print("   A browser window will open — sign in with phillipgj@gmail.com")
            print("   If wrong account opens, copy the URL and paste in correct browser")
            print("="*60 + "\n")
            flow  = InstalledAppFlow.from_client_secrets_file(
                GOOGLE_CREDENTIALS_FILE, SCOPES
            )
            creds = flow.run_local_server(port=0)

        Path(GOOGLE_TOKEN_FILE).parent.mkdir(parents=True, exist_ok=True)
        with open(GOOGLE_TOKEN_FILE, "w") as f:
            f.write(creds.to_json())
        print("✅ Google Drive authenticated!")

    return build("drive", "v3", credentials=creds)



def refresh_drive_service(service, creds_path: str, token_time: float) -> tuple:
    """
    Proactively refreshes Google Drive service every 45 minutes.
    Returns (service, new_token_time)
    """
    elapsed = time.time() - token_time
    if elapsed > 2700:  # 45 minutes
        print(f"\n   🔄 Proactively refreshing Google token...")
        try:
            creds = Credentials.from_authorized_user_file(
                creds_path, SCOPES
            )
            if creds.expired:
                creds.refresh(Request())
                with open(creds_path, "w") as f:
                    f.write(creds.to_json())
            service    = build("drive", "v3", credentials=creds)
            token_time = time.time()
            print(f"   ✅ Google token refreshed\n")
        except Exception as e:
            print(f"   ⚠️  Token refresh failed: {e}")
    return service, token_time

# ── Folder Management ────────────────────────────────────────

def get_or_create_folder(service, folder_name: str, parent_id: str = None) -> str:
    """Gets existing folder ID or creates new one in Google Drive."""
    query = (
        f"name='{folder_name}' and "
        f"mimeType='application/vnd.google-apps.folder' and "
        f"trashed=false"
    )
    if parent_id:
        query += f" and '{parent_id}' in parents"

    results = service.files().list(q=query, fields="files(id, name)").execute()
    files   = results.get("files", [])

    if files:
        return files[0]["id"]

    metadata = {
        "name":     folder_name,
        "mimeType": "application/vnd.google-apps.folder"
    }
    if parent_id:
        metadata["parents"] = [parent_id]

    folder = service.files().create(body=metadata, fields="id").execute()
    print(f"   📁 Created: {folder_name}")
    return folder["id"]


# ── List All Photos ──────────────────────────────────────────

def list_all_photos(service) -> list:
    """Lists all photos in Google Drive ordered by date taken."""
    print(f"\n🔍 Scanning Google Drive for all photos...")

    mime_query = " or ".join([f"mimeType='{m}'" for m in MIME_TYPES])
    query      = f"({mime_query}) and trashed=false"
    all_photos = []
    page_token = None

    while True:
        params = {
            "q":        query,
            "fields":   "nextPageToken, files(id, name, mimeType, size, createdTime, imageMediaMetadata)",
            "pageSize": 1000,
            "orderBy":  "createdTime"
        }
        if page_token:
            params["pageToken"] = page_token

        results    = service.files().list(**params).execute()
        files      = results.get("files", [])
        all_photos.extend(files)
        page_token = results.get("nextPageToken")
        if not page_token:
            break

    print(f"✅ Found {len(all_photos)} photos in Google Drive")
    return all_photos


# ── Date Extraction ──────────────────────────────────────────

def extract_datetime(photo: dict) -> datetime:
    """Extracts best available datetime from photo metadata."""
    image_meta = photo.get("imageMediaMetadata", {})
    exif_time  = image_meta.get("time")

    if exif_time:
        try:
            return datetime.strptime(exif_time, "%Y:%m:%d %H:%M:%S")
        except Exception:
            pass

    created = photo.get("createdTime", "")
    if created:
        try:
            return datetime.fromisoformat(
                created.replace("Z", "+00:00")
            ).replace(tzinfo=None)
        except Exception:
            pass

    return datetime(2000, 1, 1)  # fallback


def fmt_date(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d")

def fmt_ym(dt: datetime) -> str:
    return dt.strftime("%Y-%m")

def fmt_year(dt: datetime) -> str:
    return dt.strftime("%Y")


# ── Sports Detection ─────────────────────────────────────────

def is_sports_context(reasoning: str) -> bool:
    """
    Checks if Gemini's reasoning mentions sports keywords.
    Used to flag photos as sports-related.
    """
    reasoning_lower = reasoning.lower()
    return any(kw in reasoning_lower for kw in SPORTS_KEYWORDS)


def detect_sport_type(reasoning: str) -> str:
    """
    Tries to identify the specific sport from Gemini's reasoning.
    Returns sport name or 'General-Sports' if unclear.
    """
    reasoning_lower = reasoning.lower()
    sport_map = {
        "baseball":   "Baseball",
        "basketball": "Basketball",
        "football":   "Football",
        "soccer":     "Soccer",
        "hockey":     "Hockey",
        "tennis":     "Tennis",
        "golf":       "Golf",
        "swimming":   "Swimming",
        "track":      "Track-and-Field",
        "volleyball": "Volleyball",
        "lacrosse":   "Lacrosse",
    }
    for keyword, sport_name in sport_map.items():
        if keyword in reasoning_lower:
            return sport_name
    return "General-Sports"


# ── Time Grouping Analysis ───────────────────────────────────

def build_time_groups(classified_items: list) -> dict:
    """
    Analyzes all classified photos and builds a map of
    file_id → final_folder based on time proximity rules:

    Rules:
    1. Photos within 72hrs of Multiple-People photos
       → pulled into Vacation group
    2. Photos within 12hrs of sports photos
       → pulled into Sports group
    3. Multiple-People spanning 72+ hours
       → Vacation group
    4. Multiple-People within 72hrs
       → Family group

    Returns: {file_id: {"folder_type": str, "label": str, "sport": str}}
    """
    result = {}

    # Separate by category
    people_photos  = [i for i in classified_items if i["category"] in
                      ["Multiple-People", "Mixed-People-Landscape", "Mixed-People-Building"]
                      and not i.get("is_sports")]
    sports_photos  = [i for i in classified_items if i.get("is_sports")]
    other_photos   = [i for i in classified_items if i["category"] in
                      ["Landscape", "Building", "Mixed-People-Landscape", "Mixed-People-Building"]
                      and not i.get("is_sports")]

    # ── Vacation Detection ───────────────────────────────────
    # Group consecutive people photos by time proximity
    if people_photos:
        people_photos.sort(key=lambda x: x["datetime_obj"])
        current_group = [people_photos[0]]
        vacation_groups = []

        for photo in people_photos[1:]:
            prev_dt = current_group[-1]["datetime_obj"]
            curr_dt = photo["datetime_obj"]
            gap_hrs = abs((curr_dt - prev_dt).total_seconds() / 3600)

            if gap_hrs <= VACATION_THRESHOLD_HOURS:
                current_group.append(photo)
            else:
                vacation_groups.append(current_group)
                current_group = [photo]
        vacation_groups.append(current_group)

        for group in vacation_groups:
            if len(group) < 2:
                continue
            span_hrs = abs((
                group[-1]["datetime_obj"] - group[0]["datetime_obj"]
            ).total_seconds() / 3600)

            if span_hrs >= VACATION_THRESHOLD_HOURS:
                label = f"Vacation_{fmt_ym(group[0]['datetime_obj'])}"
                for p in group:
                    result[p["file_id"]] = {
                        "folder_type": "Vacation",
                        "label":       label,
                        "sport":       ""
                    }
            else:
                for p in group:
                    result[p["file_id"]] = {
                        "folder_type": "Family",
                        "label":       fmt_ym(p["datetime_obj"]),
                        "sport":       ""
                    }

    # ── Sports Detection ─────────────────────────────────────
    for sp in sports_photos:
        sport_name = sp.get("sport_type", "General-Sports")
        result[sp["file_id"]] = {
            "folder_type": "Sports",
            "label":       fmt_ym(sp["datetime_obj"]),
            "sport":       sport_name
        }

    # ── Pull nearby Landscape/Building into Vacation/Sports ──
    # Build timestamp lists for people and sports
    people_times = [p["datetime_obj"] for p in people_photos
                    if p["file_id"] in result and
                    result[p["file_id"]]["folder_type"] in ["Vacation", "Family"]]
    sports_times = [p["datetime_obj"] for p in sports_photos]

    for photo in other_photos:
        if photo["file_id"] in result:
            continue  # Already assigned

        photo_dt = photo["datetime_obj"]

        # Check proximity to sports (12hr window)
        near_sports = any(
            abs((photo_dt - st).total_seconds() / 3600) <= SPORTS_WINDOW_HOURS
            for st in sports_times
        )
        if near_sports:
            # Find closest sports photo to get sport type
            closest_sport = min(
                sports_photos,
                key=lambda x: abs((photo_dt - x["datetime_obj"]).total_seconds())
            )
            result[photo["file_id"]] = {
                "folder_type": "Sports",
                "label":       fmt_ym(photo_dt),
                "sport":       closest_sport.get("sport_type", "General-Sports")
            }
            continue

        # Check proximity to vacation people (72hr window)
        near_vacation = any(
            abs((photo_dt - pt).total_seconds() / 3600) <= VACATION_THRESHOLD_HOURS
            for pt in people_times
        )
        if near_vacation:
            # Find the vacation label from nearest people photo
            closest_people = min(
                [p for p in people_photos if p["file_id"] in result],
                key=lambda x: abs((photo_dt - x["datetime_obj"]).total_seconds()),
                default=None
            )
            if closest_people:
                vac_info = result[closest_people["file_id"]]
                result[photo["file_id"]] = {
                    "folder_type": vac_info["folder_type"],
                    "label":       vac_info["label"],
                    "sport":       ""
                }

    return result


# ── Download ─────────────────────────────────────────────────

def download_temp_gdrive(service, file_id: str, filename: str) -> str:
    """Downloads one photo from Google Drive to temp folder."""
    Path(TEMP_DIR).mkdir(parents=True, exist_ok=True)
    local_path = Path(TEMP_DIR) / filename

    try:
        request    = service.files().get_media(fileId=file_id)
        buffer     = io.BytesIO()
        downloader = MediaIoBaseDownload(buffer, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()

        with open(local_path, "wb") as f:
            f.write(buffer.getvalue())

        if local_path.stat().st_size < 1024:
            local_path.unlink()
            return None

        return str(local_path)

    except Exception as e:
        print(f"   ❌ Download failed: {filename} — {e}")
        return None


def delete_temp(local_path: str):
    try:
        if local_path and Path(local_path).exists():
            Path(local_path).unlink()
    except Exception:
        pass


# ── Move File in Google Drive ────────────────────────────────

def move_and_rename_gdrive(service, file_id: str, new_name: str, dest_folder_id: str) -> bool:
    """
    Moves and renames a file in Google Drive.
    Properly retrieves and removes ALL current parents before adding new one.
    """
    try:
        # Get current parents
        file_meta = service.files().get(
            fileId=file_id,
            fields="parents, name"
        ).execute()

        current_parents = file_meta.get("parents", [])

        # If already in destination folder — just rename
        if dest_folder_id in current_parents and len(current_parents) == 1:
            service.files().update(
                fileId=file_id,
                body={"name": new_name},
                fields="id, name"
            ).execute()
            return True

        # Build remove string — must include ALL current parents
        remove_parents = ",".join(current_parents) if current_parents else None

        # Build update params
        update_params = {
            "fileId":    file_id,
            "addParents": dest_folder_id,
            "body":      {"name": new_name},
            "fields":    "id, parents, name"
        }

        # Only remove parents if there are any to remove
        if remove_parents:
            update_params["removeParents"] = remove_parents

        service.files().update(**update_params).execute()
        return True

    except Exception as e:
        print(f"   ❌ Move/rename failed: {e}")
        return False

# ── Gemini Classification ────────────────────────────────────

def classify_photo(local_path: str, retries: int = 3) -> dict:
    """
    Classifies photo using Gemini Vision.
    Detects category, people count, sports context, and sport type.
    """
    categories_str = ", ".join(PHOTO_CATEGORIES)
    prompt = f"""You are a smart personal photo classifier.

Analyze this photo carefully.

CATEGORIES (choose exactly one):
- Single-Person: exactly one person is the clear main subject
- Multiple-People: 2 or more people visible
- Cars: a vehicle is the PRIMARY subject (not just background)
- Landscape: nature/scenery/outdoors with NO people
- Building: architecture/structures with NO people
- Animal: pets or wildlife as main subject
- Mixed-People-Landscape: people in outdoor/nature settings
- Mixed-People-Building: people at or inside buildings
- Cannabis: cannabis plants, grow rooms, cultivation equipment, sometimes a person present but plant is main subject
- Music: musicians with instruments, concerts, light shows, DJ equipment, bands performing, music venues
- Unclassified: genuinely cannot determine

ADDITIONAL DETECTION:
- Count ALL visible people
- Note if this appears to be a SPORTS photo (uniforms, equipment, fields, courts, games)
- If sports, identify the specific sport if possible
- Note if this looks like a VACATION or TRAVEL photo

Respond in this EXACT format (no extra text):
CATEGORY: [category]
PEOPLE_COUNT: [number or 0]
IS_SPORTS: [Yes / No]
SPORT_TYPE: [Baseball/Basketball/Soccer/Football/Hockey/Tennis/Golf/Swimming/Track-and-Field/General-Sports/None]
IS_VACATION: [Yes / No]
CONFIDENCE: [High / Medium / Low]
REASONING: [one sentence]"""

    for attempt in range(1, retries + 1):
        try:
            img      = Image.open(local_path)
            response = gemini_client.models.generate_content(
                model=GEMINI_MODEL,
                contents=[prompt, img]
            )
            text   = response.text.strip()
            result = {
                "category":     "Unclassified",
                "people_count": 0,
                "is_sports":    False,
                "sport_type":   "None",
                "is_vacation":  False,
                "confidence":   "Low",
                "reasoning":    "Could not parse"
            }

            for line in text.split("\n"):
                line = line.strip()
                if line.startswith("CATEGORY:"):
                    val = line.replace("CATEGORY:", "").strip()
                    result["category"] = val if val in PHOTO_CATEGORIES else "Unclassified"
                elif line.startswith("PEOPLE_COUNT:"):
                    try:
                        result["people_count"] = int(line.replace("PEOPLE_COUNT:", "").strip())
                    except Exception:
                        result["people_count"] = 0
                elif line.startswith("IS_SPORTS:"):
                    result["is_sports"] = "yes" in line.lower()
                elif line.startswith("SPORT_TYPE:"):
                    result["sport_type"] = line.replace("SPORT_TYPE:", "").strip()
                elif line.startswith("IS_VACATION:"):
                    result["is_vacation"] = "yes" in line.lower()
                elif line.startswith("CONFIDENCE:"):
                    result["confidence"] = line.replace("CONFIDENCE:", "").strip()
                elif line.startswith("REASONING:"):
                    result["reasoning"] = line.replace("REASONING:", "").strip()

            return result

        except Exception as e:
            print(f"   ⚠️  Gemini attempt {attempt}/{retries}: {e}")
            if attempt < retries:
                wait = attempt * 3
                print(f"   ⏳ Retrying in {wait}s...")
                time.sleep(wait)

    return {
        "category": "Unclassified",
        "people_count": 0,
        "is_sports": False,
        "sport_type": "None",
        "is_vacation": False,
        "confidence": "Low",
        "reasoning": "Gemini failed after retries"
    }


# ── Destination Folder Logic ─────────────────────────────────

def get_destination_folder(
    service,
    item: dict,
    time_group: dict,
    output_folder_id: str,
    folder_cache: dict
) -> tuple:
    """
    Determines correct Google Drive destination folder.
    Returns (folder_id, folder_path_description)
    """
    # Safe extraction with fallbacks for slim progress entries
    category   = item.get("category", "Unclassified")
    file_id    = item.get("file_id", "")

    # Rebuild date fields if missing from slim progress
    date_str   = item.get("date_str", "2000-01-01")
    year_month = item.get("year_month", date_str[:7] if len(date_str) >= 7 else "2000-01")
    year       = item.get("year", date_str[:4] if len(date_str) >= 4 else "2000")

    def cf(key: str, name: str, parent_id: str) -> str:
        """Cached folder creation."""
        if key not in folder_cache:
            folder_cache[key] = get_or_create_folder(service, name, parent_id)
        return folder_cache[key]

    # ── Check time group assignment first ────────────────────
    tg = time_group.get(file_id)

    if tg:
        folder_type = tg["folder_type"]
        label       = tg["label"]
        sport       = tg["sport"]

        if folder_type == "Vacation":
            vac_root = cf("Vacations", "Vacations", output_folder_id)
            trip_fld = cf(f"Vacations/{label}", label, vac_root)
            return trip_fld, f"Vacations/{label}"

        elif folder_type == "Family":
            fam_root = cf("Family", "Family", output_folder_id)
            fam_ym   = cf(f"Family/{label}", label, fam_root)
            return fam_ym, f"Family/{label}"

        elif folder_type == "Sports":
            sport_root = cf("Sports", "Sports", output_folder_id)
            sport_fld  = cf(f"Sports/{sport}", sport, sport_root)
            sport_ym   = cf(f"Sports/{sport}/{label}", label, sport_fld)
            return sport_ym, f"Sports/{sport}/{label}"

    # ── Category-based routing (no time group) ───────────────

    if category == "Single-Person":
        people_root = cf("People", "People", output_folder_id)
        people_ym   = cf(f"People/{year_month}", year_month, people_root)
        return people_ym, f"People/{year_month}"

    elif category == "Multiple-People":
        # Sports context
        if item.get("is_sports"):
            sport      = item.get("sport_type", "General-Sports")
            sport_root = cf("Sports", "Sports", output_folder_id)
            sport_fld  = cf(f"Sports/{sport}", sport, sport_root)
            sport_ym   = cf(f"Sports/{sport}/{year_month}", year_month, sport_fld)
            return sport_ym, f"Sports/{sport}/{year_month}"
        # Vacation context
        elif item.get("is_vacation"):
            vac_root = cf("Vacations", "Vacations", output_folder_id)
            label    = f"Vacation_{year_month}"
            trip_fld = cf(f"Vacations/{label}", label, vac_root)
            return trip_fld, f"Vacations/{label}"
        # Default family
        else:
            fam_root = cf("Family", "Family", output_folder_id)
            fam_ym   = cf(f"Family/{year_month}", year_month, fam_root)
            return fam_ym, f"Family/{year_month}"

    elif category == "Cars":
        cars_root = cf("Cars", "Cars", output_folder_id)
        cars_yr   = cf(f"Cars/{year}", year, cars_root)
        return cars_yr, f"Cars/{year}"

    elif category == "Landscape":
        land_root = cf("Landscape", "Landscape", output_folder_id)
        land_ym   = cf(f"Landscape/{year_month}", year_month, land_root)
        return land_ym, f"Landscape/{year_month}"

    elif category == "Building":
        arch_root = cf("Architecture-Misc", "Architecture-Misc", output_folder_id)
        arch_ym   = cf(f"Architecture-Misc/{year_month}", year_month, arch_root)
        return arch_ym, f"Architecture-Misc/{year_month}"

    elif category == "Animal":
        ani_root = cf("Animals", "Animals", output_folder_id)
        ani_ym   = cf(f"Animals/{year_month}", year_month, ani_root)
        return ani_ym, f"Animals/{year_month}"

    elif category == "Mixed-People-Landscape":
        if item.get("is_sports"):
            sport      = item.get("sport_type", "General-Sports")
            sport_root = cf("Sports", "Sports", output_folder_id)
            sport_fld  = cf(f"Sports/{sport}", sport, sport_root)
            sport_ym   = cf(f"Sports/{sport}/{year_month}", year_month, sport_fld)
            return sport_ym, f"Sports/{sport}/{year_month}"
        elif item.get("is_vacation"):
            vac_root = cf("Vacations", "Vacations", output_folder_id)
            label    = f"Vacation_{year_month}"
            trip_fld = cf(f"Vacations/{label}", label, vac_root)
            return trip_fld, f"Vacations/{label}"
        else:
            land_root = cf("Landscape", "Landscape", output_folder_id)
            land_ym   = cf(f"Landscape/{year_month}", year_month, land_root)
            return land_ym, f"Landscape/{year_month}"

    elif category == "Mixed-People-Building":
        if item.get("is_sports"):
            sport      = item.get("sport_type", "General-Sports")
            sport_root = cf("Sports", "Sports", output_folder_id)
            sport_fld  = cf(f"Sports/{sport}", sport, sport_root)
            sport_ym   = cf(f"Sports/{sport}/{year_month}", year_month, sport_fld)
            return sport_ym, f"Sports/{sport}/{year_month}"
        elif item.get("is_vacation"):
            vac_root = cf("Vacations", "Vacations", output_folder_id)
            label    = f"Vacation_{year_month}"
            trip_fld = cf(f"Vacations/{label}", label, vac_root)
            return trip_fld, f"Vacations/{label}"
        else:
            arch_root = cf("Architecture-Misc", "Architecture-Misc", output_folder_id)
            arch_ym   = cf(f"Architecture-Misc/{year_month}", year_month, arch_root)
            return arch_ym, f"Architecture-Misc/{year_month}"
    elif category == "Cannabis":
        can_root = cf("Cannabis", "Cannabis", output_folder_id)
        can_ym   = cf(f"Cannabis/{year_month}", year_month, can_root)
        return can_ym, f"Cannabis/{year_month}"

    elif category == "Music":
        mus_root = cf("Music", "Music", output_folder_id)
        mus_ym   = cf(f"Music/{year_month}", year_month, mus_root)
        return mus_ym, f"Music/{year_month}"

    else:
        # Unclassified
        unc_root = cf("Unclassified", "Unclassified", output_folder_id)
        return unc_root, "Unclassified"


#---Add Inbox Processing--------------------------
def process_personal_inbox(service, output_folder_id: str, folder_cache: dict):
    """
    Processes photos from PERSONAL_PHOTO_INBOX folder in Google Drive.
    Classifies and moves them to correct Sorted Photos subfolders.
    """
    print(f"\n{'='*60}")
    print(f"  📬 PERSONAL PHOTO INBOX PROCESSOR")
    print(f"{'='*60}")

    # Find inbox folder
    query   = f"name='{GDRIVE_INBOX_FOLDER}' and mimeType='application/vnd.google-apps.folder' and trashed=false"
    results = service.files().list(q=query, fields="files(id, name)").execute()
    files   = results.get("files", [])

    if not files:
        print(f"📭 '{GDRIVE_INBOX_FOLDER}' folder not found in Google Drive")
        print(f"   Create a folder named '{GDRIVE_INBOX_FOLDER}' and add photos to it")
        return

    inbox_id = files[0]["id"]

    # List all photos in inbox
    mime_query  = " or ".join([f"mimeType='{m}'" for m in MIME_TYPES])
    inbox_query = f"({mime_query}) and '{inbox_id}' in parents and trashed=false"
    results     = service.files().list(
        q=inbox_query,
        fields="files(id, name, mimeType, createdTime, imageMediaMetadata)",
        pageSize=1000
    ).execute()
    inbox_photos = results.get("files", [])

    if not inbox_photos:
        print(f"📭 PERSONAL_PHOTO_INBOX is empty — nothing to process")
        return

    print(f"  Found {len(inbox_photos)} photos to process\n")

    for i, photo in enumerate(inbox_photos):
        file_id  = photo["id"]
        filename = photo["name"]
        dt       = extract_datetime(photo)

        print(f"\n[{i+1}/{len(inbox_photos)}] {filename}")
        print(f"   📅 {fmt_date(dt)}")

        # Download temporarily
        local_path = download_temp_gdrive(service, file_id, filename)
        if not local_path:
            print(f"   ❌ Download failed — skipping")
            continue

        # Classify
        result   = classify_photo(local_path)
        category = result["category"]
        print(f"   🏷️  {category} ({result['confidence']})")

        delete_temp(local_path)

        # Get destination folder
        item = {
            "file_id":     file_id,
            "filename":    filename,
            "category":    category,
            "is_sports":   result.get("is_sports", False),
            "sport_type":  result.get("sport_type", "None"),
            "is_vacation": result.get("is_vacation", False),
            "date_str":    fmt_date(dt),
            "year_month":  fmt_ym(dt),
            "year":        fmt_year(dt),
        }

        dest_folder_id, folder_path = get_destination_folder(
            service, item, {}, output_folder_id, folder_cache
        )

        # Build new filename
        ext          = Path(filename).suffix.lower()
        stem         = Path(filename).stem
        new_filename = f"{category}_{fmt_date(dt)}_{stem}{ext}"

        # Move from inbox to sorted location
        moved = move_and_rename_gdrive(service, file_id, new_filename, dest_folder_id)

        if moved:
            print(f"   ✅ Moved → {folder_path}/{new_filename}")
        else:
            print(f"   ❌ Move failed")

        time.sleep(RATE_LIMIT_SEC)

    print(f"\n✅ Inbox processing complete!")

# ── Progress Helpers ─────────────────────────────────────────

def load_progress() -> dict:
    if Path(PROGRESS_FILE).exists():
        try:
            with open(PROGRESS_FILE, "r") as f:
                data = json.load(f)
            done = sum(1 for v in data.values() if v.get("moved"))
            print(f"♻️  Resuming — {done} photos already processed")
            return data
        except Exception:
            pass
    return {}


def save_progress(progress: dict):
    Path(PROGRESS_FILE).parent.mkdir(parents=True, exist_ok=True)
    # Remove non-serializable datetime objects before saving
    clean = {}
    for k, v in progress.items():
        clean[k] = {kk: vv for kk, vv in v.items() if kk != "datetime_obj"}
    with open(PROGRESS_FILE, "w") as f:
        json.dump(clean, f, indent=2, default=str)


# ── Main Agent ───────────────────────────────────────────────

def run_gdrive_sorter():
    print("\n" + "="*60)
    print("  📸 PHILLIP'S SMART GOOGLE DRIVE PHOTO SORTER v3")
    print("  🧠 Smart time-grouping for Vacations & Sports")
    print("  👨 People | 🏖️  Vacations | ⚾ Sports | 🚗 Cars")
    print("  🏔️  Landscape | 🏛️  Buildings | 🐾 Animals")
    print("="*60)

    # STEP 1: Authenticate
    print("\n🔐 STEP 1: Connecting to Google Drive...")
    service = get_drive_service()

    # STEP 2: Set up output folder
    print(f"\n📁 STEP 2: Setting up '{GDRIVE_OUTPUT_FOLDER}' folder...")
    output_folder_id = get_or_create_folder(service, GDRIVE_OUTPUT_FOLDER)
    folder_cache     = {}

    # STEP 3: List all photos
    print(f"\n🔍 STEP 3: Listing all photos...")
    photos = list_all_photos(service)

    if not photos:
        print("❌ No photos found in Google Drive.")
        return

    # STEP 4: Load progress
    progress  = load_progress()
    total     = len(photos)
    done      = sum(1 for p in photos if p["id"] in progress and progress[p["id"]].get("moved"))
    remaining = total - done

    print(f"\n📊 Status:")
    print(f"   Total photos:       {total}")
    print(f"   Already processed:  {done}")
    print(f"   Remaining:          {remaining}")

    token_time = time.time()

    # STEP 5: Classify all photos
    print(f"\n🔍 STEP 4: Classifying all {total} photos with Gemini Vision...")
    Path(TEMP_DIR).mkdir(parents=True, exist_ok=True)

    classified_items = []

    for i, photo in enumerate(photos):
        file_id  = photo["id"]
        filename = photo["name"]
        dt       = extract_datetime(photo)

        # Proactively refresh Google token every 45 minutes
        service, token_time = refresh_drive_service(
            service, GOOGLE_TOKEN_FILE, token_time
        )
                # Skip already classified and moved
        if file_id in progress and progress[file_id].get("moved"):
            item = progress[file_id]
            item["datetime_obj"] = dt
            if "year_month" not in item:
                item["year_month"] = fmt_ym(dt)
            if "year" not in item:
                item["year"] = fmt_year(dt)
            if "date_str" not in item:
                item["date_str"] = fmt_date(dt)
            if "is_sports" not in item:
                item["is_sports"] = False
            if "sport_type" not in item:
                item["sport_type"] = "None"
            if "is_vacation" not in item:
                item["is_vacation"] = False
            classified_items.append(item)
            print(f"   [{i+1}/{total}] ⏭️  {filename}")
            continue

        # Skip already classified but not yet moved
        if file_id in progress and progress[file_id].get("category"):
            item = progress[file_id]
            item["datetime_obj"] = dt
            if "year_month" not in item:
                item["year_month"] = fmt_ym(dt)
            if "year" not in item:
                item["year"] = fmt_year(dt)
            if "date_str" not in item:
                item["date_str"] = fmt_date(dt)
            if "is_sports" not in item:
                item["is_sports"] = False
            if "sport_type" not in item:
                item["sport_type"] = "None"
            if "is_vacation" not in item:
                item["is_vacation"] = False
            classified_items.append(item)
            print(f"   [{i+1}/{total}] ♻️  Already classified: {filename} → {item['category']}")
            continue

        # Everything below stays exactly as it was
        print(f"\n   [{i+1}/{total}] {filename}")
        print(f"   📅 {fmt_date(dt)}")

        # Download temporarily
        local_path = download_temp_gdrive(service, file_id, filename)
        if not local_path:
            item = {
                "file_id":      file_id,
                "filename":     filename,
                "category":     "Unclassified",
                "people_count": 0,
                "is_sports":    False,
                "sport_type":   "None",
                "is_vacation":  False,
                "confidence":   "Low",
                "reasoning":    "Download failed",
                "date_str":     fmt_date(dt),
                "year_month":   fmt_ym(dt),
                "year":         fmt_year(dt),
                "datetime_obj": dt,
                "moved":        False
            }
            progress[file_id] = item
            save_progress(progress)
            classified_items.append(item)
            continue

        # Classify with Gemini
        result = classify_photo(local_path)
        delete_temp(local_path)
        time.sleep(RATE_LIMIT_SEC)

        print(f"   🏷️  {result['category']} | "
              f"👥 {result['people_count']} people | "
              f"⚾ Sports: {result['is_sports']} | "
              f"🏖️  Vacation: {result['is_vacation']}")

        item = {
            "file_id":      file_id,
            "filename":     filename,
            "category":     result["category"],
            "people_count": result["people_count"],
            "is_sports":    result["is_sports"],
            "sport_type":   result["sport_type"],
            "is_vacation":  result["is_vacation"],
            "confidence":   result["confidence"],
            "reasoning":    result["reasoning"],
            "date_str":     fmt_date(dt),
            "year_month":   fmt_ym(dt),
            "year":         fmt_year(dt),
            "datetime_obj": dt,
            "moved":        False
        }
        progress[file_id] = item
        save_progress(progress)
        classified_items.append(item)

    # STEP 6: Build time groups
    print(f"\n🧠 STEP 5: Analyzing time groups (Vacations & Sports)...")
    time_group = build_time_groups(classified_items)

    vacation_count = sum(1 for v in time_group.values() if v["folder_type"] == "Vacation")
    sports_count   = sum(1 for v in time_group.values() if v["folder_type"] == "Sports")
    family_count   = sum(1 for v in time_group.values() if v["folder_type"] == "Family")

    print(f"   🏖️  Vacation photos detected:  {vacation_count}")
    print(f"   ⚾ Sports photos detected:    {sports_count}")
    print(f"   👨‍👩‍👦 Family photos detected:    {family_count}")

    # STEP 7: Move files to correct folders
    print(f"\n📁 STEP 6: Moving files to organized folders...")
    report_rows = []

    for item in classified_items:
        file_id  = item["file_id"]
        filename = item["filename"]

        # Skip already moved
        if item.get("moved"):
            report_rows.append(item)
            continue

        # Get destination
        dest_folder_id, folder_path = get_destination_folder(
            service, item, time_group, output_folder_id, folder_cache
        )

        # Build new filename: Category_YYYY-MM-DD_originalname
        ext          = Path(filename).suffix.lower()
        stem         = Path(filename).stem
        category     = item["category"]
        new_filename = f"{category}_{item['date_str']}_{stem}{ext}"

        # Move and rename in Google Drive
        print(f"   📦 {filename}")
        print(f"      → {folder_path}/{new_filename}")

        moved = move_and_rename_gdrive(service, file_id, new_filename, dest_folder_id)

        item["moved"]        = moved
        item["new_filename"] = new_filename
        item["folder_path"]  = folder_path
        progress[file_id]    = item
        save_progress(progress)
        report_rows.append(item)

        if moved:
            print(f"      ✅ Moved successfully")
        else:
            print(f"      ❌ Move failed")

    # STEP 8: Generate report
    print(f"\n📊 STEP 7: Generating final report...")
    clean_rows = [{k: v for k, v in r.items() if k != "datetime_obj"} for r in report_rows]

    if clean_rows:
        df = pd.DataFrame(clean_rows)
        Path(REPORT_PATH).parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(REPORT_PATH, index=False)

        print(f"\n{'='*60}")
        print(f"  ✅ GOOGLE DRIVE PHOTO SORTER COMPLETE!")
        print(f"  ☁️  Sorted → Google Drive/{GDRIVE_OUTPUT_FOLDER}/")
        print(f"  📊 Report → {REPORT_PATH}")
        print(f"{'='*60}\n")

        success_df = df[df["moved"] == True]
        if not success_df.empty:
            # Category summary
            summary = success_df.groupby("category")["filename"].count().reset_index()
            summary.columns = ["Category", "Photo Count"]
            summary = summary.sort_values("Photo Count", ascending=False)
            print("📊 Photos by Category:")
            print(summary.to_string(index=False))
            print(f"\n  TOTAL MOVED: {summary['Photo Count'].sum()} of {total} photos")

            # Folder summary
            if "folder_path" in success_df.columns:
                folder_summary = success_df.groupby("folder_path")["filename"].count().reset_index()
                folder_summary.columns = ["Destination Folder", "Count"]
                folder_summary = folder_summary.sort_values("Count", ascending=False)
                print(f"\n📁 Photos by Destination Folder:")
                print(folder_summary.to_string(index=False))

                 # Sports breakdown
        if "is_sports" in success_df.columns:
            sports_df = success_df[success_df["is_sports"] == True]
            if not sports_df.empty and "sport_type" in sports_df.columns:
                sport_summary = sports_df.groupby(
                    "sport_type"
                )["filename"].count().reset_index()
                sport_summary.columns = ["Sport", "Photo Count"]
                print(f"\n⚾ Sports Breakdown:")
                print(sport_summary.to_string(index=False))

    # ← ADD THIS RIGHT HERE — last thing in run_gdrive_sorter
    # Process inbox if it exists
    print(f"\n📬 Checking PERSONAL_PHOTO_INBOX...")
    process_personal_inbox(service, output_folder_id, folder_cache)


if __name__ == "__main__":    # ← This line is already there — don't touch it
    run_gdrive_sorter()