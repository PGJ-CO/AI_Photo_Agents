# tools/phase_detector.py
# ============================================================
# Detects renovation phase (Before/During/After) from photos
# Uses Gemini Vision to analyze renovation state
# ============================================================

import time
from PIL import Image
from google import genai
from config import GEMINI_API_KEY, GEMINI_MODEL

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:
    pass

client = genai.Client(api_key=GEMINI_API_KEY)


def detect_phase(image_path: str, room: str = "") -> str:
    """
    Detects whether a property photo is Before, During, or After renovation.

    Before:  Original condition — dated finishes, worn materials, no work started
    During:  Renovation in progress — exposed framing, tools, debris, partial work
    After:   Completed renovation — fresh finishes, clean, move-in ready

    Returns: "Before", "During", "After", or "Unknown"
    """
    room_context = f"This is a photo of a {room}. " if room else ""

    prompt = f"""{room_context}You are analyzing a real estate renovation photo.
Determine which phase of renovation this photo represents:

- Before: Original condition before any work. May show dated/worn finishes,
  old fixtures, original materials. Property looks lived-in or neglected.

- During: Renovation actively in progress. May show exposed framing, drywall,
  subfloor, construction debris, tools, partial installations, plastic sheeting,
  or incomplete work.

- After: Renovation complete. Shows fresh paint, new fixtures, clean finishes,
  move-in ready condition. Everything looks new and complete.

- Unknown: Cannot determine renovation phase from this photo.

Respond with ONLY one word: Before, During, After, or Unknown"""

    for attempt in range(1, 3):
        try:
            img      = Image.open(image_path)
            response = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=[prompt, img]
            )
            phase = response.text.strip().capitalize()
            if phase in ["Before", "During", "After", "Unknown"]:
                return phase
            return "Unknown"
        except Exception as e:
            if attempt < 2:
                time.sleep(3)
    return "Unknown"


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        phase = detect_phase(sys.argv[1])
        print(f"Phase: {phase}")
