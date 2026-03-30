# Kavana Ventures — AI Photo Agents

Automated photo classification and organization using Google Gemini Vision.
Built by Phillip Jacobson | March 2026

## What It Does

### Property Photo Agent
- Streams photos from OneDrive cloud (no bulk downloads)
- Classifies room type using Gemini Vision
- Detects renovation phase (Before/During/After)
- Organizes into: [Property]/Photos/[Room]/[Phase]/

### Personal Photo Agent
- Sorts Google Drive personal photos by category
- Smart time-grouping detects vacations and sports events
- Categories: People, Family, Vacations, Sports, Cars, Cannabis, Music
- Processes PERSONAL_PHOTO_INBOX automatically

## Scripts

- main_cloud.py — Property photo classifier (OneDrive)
- gdrive_photo_sorter.py — Personal photo sorter (Google Drive)
- inbox_watcher.py — Property inbox processor
- reclassify_unclassified.py — Fix unclassified photos
- rename_by_classification.py — Rename by room/property/order
- reorganize_to_property_structure.py — Move to property folders
- smart_group_namer.py — Interactive AI group naming
- review_unclassified.py — HTML visual review

## Setup

1. conda create -n kavana_agent python=3.10 -y
2. conda activate kavana_agent
3. pip install -r requirements.txt
4. cp config_template.py config.py
5. Edit config.py with your API keys

## Requirements
- Google Gemini API key (aistudio.google.com) with billing enabled
- Microsoft Azure app registration (portal.azure.com)
- Google Cloud Console OAuth credentials

## Security
Never push config.py or config_gdrive.py — they contain API keys.
Use config_template.py as a safe reference.
