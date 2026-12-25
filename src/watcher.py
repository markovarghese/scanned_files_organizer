import os
import csv
import time
import datetime
import shutil
import threading
from watchdog.observers.polling import PollingObserver
from watchdog.events import FileSystemEventHandler

from src.config import SCAN_DIRECTORY, FILE_READY_WAIT_SECONDS, SWEEP_INTERVAL_SECONDS, HISTORY_LOG_FILENAME
from src.extractor import Extractor
from src.classifier import Classifier

# We only process known extensions
VALID_EXTENSIONS = ('.pdf', '.jpg', '.jpeg', '.png')

HISTORY_COLUMNS = [
    "timestamp",
    "original_filename",
    "category",
    "new_filename",
    "destination",
    "mode",
    "model",
    "kept_original_name",
]

class ScanHandler(FileSystemEventHandler):
    def __init__(self):
        self.extractor = Extractor()
        self.classifier = Classifier()
        self._lock = threading.Lock()
        self._log_lock = threading.Lock()
        self._in_progress = set()
        
    def on_created(self, event):
        if not event.is_directory:
            self.process_file(event.src_path)

    def on_modified(self, event):
        if not event.is_directory:
            self.process_file(event.src_path)

    def scan_existing_files(self, reason: str = "periodic sweep"):
        """
        Scan the root of SCAN_DIRECTORY for any unprocessed files (e.g., files
        synced via OneDrive while the container or laptop was offline) and process them.
        """
        scan_root = os.path.abspath(SCAN_DIRECTORY)
        try:
            pending = []
            for entry in os.scandir(scan_root):
                if entry.is_file() and entry.name.lower().endswith(VALID_EXTENSIONS):
                    pending.append(entry.path)
            pending.sort(key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0)
        except Exception as e:
            print(f"[Watcher] Error scanning directory during {reason}: {e}")
            return

        if not pending:
            return

        if not self.classifier.is_available():
            print(f"[Watcher] Found {len(pending)} pending file(s) during {reason}, but Ollama is not reachable yet. Will retry later.")
            return

        print(f"[Watcher] Found {len(pending)} pending file(s) during {reason}. Processing...")
        for file_path in pending:
            self.process_file(file_path)

    def process_file(self, file_path):
        abs_path = os.path.abspath(file_path)
        scan_root = os.path.abspath(SCAN_DIRECTORY)

        # Ignore files not in root folder explicitly to avoid infinite loops when moving
        if os.path.dirname(abs_path) != scan_root:
            return
            
        if not abs_path.lower().endswith(VALID_EXTENSIONS):
            return

        if not os.path.isfile(abs_path):
            return

        with self._lock:
            if abs_path in self._in_progress:
                return
            self._in_progress.add(abs_path)

        try:
            if not self.classifier.is_available():
                print(f"[Watcher] Ollama is not reachable yet; deferring {abs_path} until next sweep.")
                return

            # Buffer Logic: make sure file is done writing (e.g. from OneDrive)
            if not self._wait_for_file_ready(abs_path):
                print(f"[Watcher] File {abs_path} might be busy, empty, or deleted, skipping.")
                return

            print(f"\n[Watcher] Processing new file: {abs_path}")
            
            # 1. Gather dynamic categories
            categories = self._get_dynamic_categories()
            
            # 2. Extract Text
            text = self.extractor.extract_text(abs_path)
            
            # 3. Classify and Rename
            category, new_filename, keep_original, mode, model_name = self.classifier.determine_classification(abs_path, text, categories)
            
            # Python heuristics: Enforce keeping original name if it looks human-generated
            orig_filename = os.path.basename(abs_path)
            orig_basename = os.path.splitext(orig_filename)[0]
            lower_name = orig_basename.lower().strip()
            is_generic = lower_name.startswith(("scan", "img", "image", "doc", "untitled", "unrecognized_file", "unnamed_file"))
            
            # If it has spaces and doesn't start with a generic scanner term, it's a human name!
            if " " in orig_basename and not is_generic:
                keep_original = True
            
            # Get the creation time of the file in UTC
            try:
                create_time = os.path.getctime(abs_path)
                dt = datetime.datetime.fromtimestamp(create_time, tz=datetime.timezone.utc)
            except Exception:
                dt = datetime.datetime.now(datetime.timezone.utc)
            timestamp_str = dt.strftime("%Y%m%d%H%M%S")
            
            # Ensure we strip out any accidentally generated extensions from the LLM
            orig_ext = os.path.splitext(abs_path)[1]
            
            if keep_original:
                final_filename = orig_filename
            else:
                base_filename = os.path.splitext(new_filename)[0].strip()
                final_filename = f"{base_filename} {timestamp_str}{orig_ext}"
                
            # 4. Move file and record history
            moved_path = self._move_file(abs_path, category, final_filename)
            if moved_path:
                self._append_history(
                    original_filename=orig_filename,
                    category=category,
                    new_filename=os.path.basename(moved_path),
                    destination=os.path.relpath(moved_path, scan_root).replace("\\", "/"),
                    mode=mode,
                    model=model_name,
                    kept_original_name=keep_original,
                )
        except Exception as e:
            print(f"[Watcher] Critical Error processing {abs_path}: {e}")
        finally:
            with self._lock:
                self._in_progress.discard(abs_path)

    def _wait_for_file_ready(self, file_path, wait_time=FILE_READY_WAIT_SECONDS, max_checks=12):
        """
        Wait until file size is non-zero and doesn't change for `wait_time` seconds,
        meaning it's completely written to disk (e.g., finished syncing from OneDrive).
        """
        try:
            if not os.path.exists(file_path):
                return False
            prev_size = os.path.getsize(file_path)
            for _ in range(max_checks):
                time.sleep(wait_time)
                if not os.path.exists(file_path):
                    return False
                curr_size = os.path.getsize(file_path)
                if curr_size > 0 and curr_size == prev_size:
                    return True
                prev_size = curr_size
            return False
        except Exception:
            return False

    def _get_dynamic_categories(self) -> list:
        """
        Gets all directories and sub-directories inside the root SCAN_DIRECTORY.
        """
        valid_cats = []
        try:
            for root, dirs, files in os.walk(SCAN_DIRECTORY):
                # Don't include the root folder itself
                if root != SCAN_DIRECTORY:
                    # Get relative path (e.g., 'Employment & Investments\W2')
                    rel_path = os.path.relpath(root, SCAN_DIRECTORY)
                    valid_cats.append(rel_path)
        except Exception as e:
            print(f"[Watcher] Category Error: {e}")
            
        # Optional: sort or filter empty strings
        return valid_cats

    def _move_file(self, src_file: str, category: str, new_filename: str):
        target_dir = os.path.join(SCAN_DIRECTORY, category)
        try:
            os.makedirs(target_dir, exist_ok=True)
            new_path = os.path.join(target_dir, new_filename)
            
            # Handle collision
            count = 1
            base, ext = os.path.splitext(new_filename)
            while os.path.exists(new_path):
                new_path = os.path.join(target_dir, f"{base}_{count}{ext}")
                count += 1
                
            shutil.move(src_file, new_path)
            print(f"[Success] Moved to: {new_path}")
            return new_path
        except Exception as e:
            print(f"[Watcher] Move Error: {e}")
            return None

    def _append_history(
        self,
        original_filename: str,
        category: str,
        new_filename: str,
        destination: str,
        mode: str,
        model: str,
        kept_original_name: bool,
    ):
        """
        Append a record of each organized file to a synced CSV log inside SCAN_DIRECTORY.
        """
        if not HISTORY_LOG_FILENAME:
            return
        log_path = os.path.join(os.path.abspath(SCAN_DIRECTORY), HISTORY_LOG_FILENAME)
        now_local = datetime.datetime.now().astimezone()
        timestamp = now_local.strftime("%Y-%m-%d %H:%M:%S %Z").strip()
        try:
            with self._log_lock:
                write_header = not os.path.exists(log_path) or os.path.getsize(log_path) == 0
                with open(log_path, mode="a", newline="", encoding="utf-8") as f:
                    writer = csv.writer(f)
                    if write_header:
                        writer.writerow(HISTORY_COLUMNS)
                    writer.writerow([
                        timestamp,
                        original_filename,
                        category,
                        new_filename,
                        destination,
                        mode,
                        model,
                        str(bool(kept_original_name)).lower(),
                    ])
        except Exception as e:
            print(f"[Watcher] History Log Error: {e}")

def run_watcher():
    if not os.path.exists(SCAN_DIRECTORY):
        os.makedirs(SCAN_DIRECTORY)
        print(f"Created base directory: {SCAN_DIRECTORY}")
        
    event_handler = ScanHandler()
    
    # Use PollingObserver instead of regular Observer because standard inotify 
    # events do not cross the Windows-to-Docker volume boundary effectively.
    observer = PollingObserver()
    
    observer.schedule(event_handler, SCAN_DIRECTORY, recursive=False)
    observer.start()
    
    print(f"Watching directory: {SCAN_DIRECTORY} for new files (catch-up sweep every {SWEEP_INTERVAL_SECONDS}s)...")
    
    # Process any files that landed while the organizer was offline (e.g., synced via OneDrive)
    event_handler.scan_existing_files(reason="startup scan")
    last_sweep = time.monotonic()

    try:
        while True:
            time.sleep(1)
            if SWEEP_INTERVAL_SECONDS > 0 and (time.monotonic() - last_sweep) >= SWEEP_INTERVAL_SECONDS:
                event_handler.scan_existing_files(reason="periodic sweep")
                last_sweep = time.monotonic()
    except KeyboardInterrupt:
        observer.stop()
    observer.join()
