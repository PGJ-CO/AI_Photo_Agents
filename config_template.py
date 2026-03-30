# config_template.py
# ============================================================
# Kavana Ventures Photo Agent — Configuration Template
# Copy this file to config.py and fill in your values
# NEVER push config.py to GitHub
# ============================================================

# --- Microsoft Azure (for OneDrive cloud streaming) ---
CLIENT_ID           = "your-azure-client-id-here"
TENANT_ID           = "your-azure-tenant-id-here"

# --- OneDrive Paths ---
ONEDRIVE_CLOUD_ROOT  = "Properties/Closed"
ONEDRIVE_BASE        = "/path/to/OneDrive/Properties/Closed"
ONEDRIVE_SORTED_ROOT = "/path/to/OneDrive/Properties/Sorted"
PROPERTY_PHOTO_INBOX = "/path/to/OneDrive/PROPERTY_PHOTO_INBOX"

# --- Google Gemini Vision API ---
# Get your key at: aistudio.google.com
GEMINI_API_KEY = "your-gemini-api-key-here"
GEMINI_MODEL   = "gemini-2.5-flash"

# --- Output Settings ---
OUTPUT_FOLDER = ONEDRIVE_SORTED_ROOT
REPORT_PATH   = "/path/to/kavana_photo_agent/output/classification_report.csv"

# --- Supported Image Types ---
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic", ".webp", ".bmp", ".tiff"}

# --- Room Categories ---
ROOM_CATEGORIES = [
    "Kitchen", "Living Room", "Bedroom", "Bathroom",
    "Dining Room", "Office", "Garage", "Basement",
    "Laundry Room", "Exterior", "Backyard", "Hallway",
    "Construction", "Documents", "Utility", "Unclassified"
]

# --- Photo Phases ---
PHOTO_PHASES = ["Before", "During", "After", "Unknown"]
