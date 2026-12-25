# Auto Scan Organizer

<div align="center">
  <img src="assets/logo.png" alt="Auto Scan Organizer Logo" width="200" />
</div>
This repository contains a Python-based Docker application that continuously watches a `Scans` directory (e.g. hooked up to your Microsoft OneDrive) and leverages a local Ollama Large Language Model to organize and intelligently rename your files. 

It handles both standard text documents (PDF/JPEG) and image-heavy files (e.g., family photos).

## Architecture overview
- **Startup & Periodic Catch-Up Sweeps:** On startup (and periodically every `SWEEP_INTERVAL_SECONDS`, defaulting to 60s), the watcher scans the root `Scans` folder for any unprocessed files that synced while Docker or the laptop was offline. If Ollama isn't reachable yet (e.g., right after boot), files are left untouched and automatically retried on the next sweep.
- **Synced Audit History Log:** Every organized file is appended to `_organizer_history.csv` in the root `Scans` folder (timestamp, original filename, category, new filename, destination path, mode, and model) so you can see where every scan went from any synced device.
- **Smart Extraction:** The program runs Optical Character Recognition (OCR) locally via Tesseract on the first two pages. It automatically detects the orientation of scans (e.g., upside down or sideways) and rotates them in memory before extracting the text.
- **Text Documents:** The extracted text is sent to the `gemma4:12b` model natively in Ollama for categorization and naming.
- **Photos, Checks & Handwriting:** If a document (PDF, JPEG, etc.) yields very little text (fewer than 5 words), it automatically uses the native vision capabilities of `gemma4:12b` to "look" at the document, describe it, and appropriately organize it.

## Requirements
- Docker
- Local Ollama running with the `gemma4:12b` model installed.

### 1. Install the Model in Ollama
This application relies on `gemma4:12b` for both its text processing and native vision capabilities. Run this command on your host:
```bash
ollama pull gemma4:12b
```

### 2. Configure Environment
A `.env.example` file is included. By default, it runs with host network defaults.
- Copy `.env.example` to `.env`.
- Ensure `HOST_SCAN_DIR` in your `.env` file accurately matches your root Windows path for Scans.

### 3. Build and Run
From the root of this repository, run:
```bash
docker-compose build
docker-compose up -d
```
You can view real-time logs using:
```bash
docker-compose logs -f
```

## How It Categorizes
The application will scan all subdirectories inside your base Scans folder and dynamically provide those as options to the LLM. 
For example, if you place a file into your OneDrive Scans folder root, and the folders `Employment -> W2` exist, it will move standard tax documents immediately into `Employment/W2`. If it cannot determine a match, it puts the file into `Miscellaneous`.

## How It Renames Files
The app contains sophisticated rules for renaming:
1. **Human-Named Override:** If your original file name contains spaces and doesn't start with generic scanner templates (e.g. `$200 gift card from Molly Aunty NY.pdf`), the Python Watcher locks it in. It will correctly categorize it via AI, but *will not touch your manual filename.*
2. **Generates from Context:** For generic filenames like `scan123.pdf`, the AI summarizes the contents into a new, concise descriptive string.
3. **Tax Document Structuring:** If the AI detects it is a tax document, it strictly overrides the name into the format `Form <ID> <Year> <Description>`.
4. **Timestamp Suffixes:** Any file that is renamed by the AI is automatically suffixed with its exact Windows filesystem creation time (in UTC) formatted as `YYYYMMDDHHMMSS` to ensure zero file-collisions forever.
