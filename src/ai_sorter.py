import datetime
import fnmatch
import re
import shutil
import stat
import time
from pathlib import Path

from logger_setup import get_logger

logger = get_logger()

CATEGORIES = {
    ".jpg": "Images", ".jpeg": "Images", ".png": "Images", ".gif": "Images", ".bmp": "Images", ".webp": "Images", ".svg": "Images", ".heic": "Images", ".tiff": "Images",
    ".pdf": "Documents", ".doc": "Documents", ".docx": "Documents", ".txt": "Documents", ".rtf": "Documents", ".odt": "Documents",
    ".xls": "Spreadsheets", ".xlsx": "Spreadsheets", ".csv": "Spreadsheets", ".ods": "Spreadsheets",
    ".ppt": "Presentations", ".pptx": "Presentations", ".odp": "Presentations",
    ".py": "Code", ".js": "Code", ".ts": "Code", ".html": "Code", ".css": "Code", ".cpp": "Code", ".c": "Code", ".java": "Code", ".json": "Code", ".xml": "Code", ".yaml": "Code", ".yml": "Code", ".sql": "Code",
    ".zip": "Archives", ".rar": "Archives", ".7z": "Archives", ".tar": "Archives", ".gz": "Archives",
    ".mp4": "Videos", ".mkv": "Videos", ".avi": "Videos", ".mov": "Videos", ".wmv": "Videos", ".flv": "Videos",
    ".mp3": "Audio", ".wav": "Audio", ".aac": "Audio", ".flac": "Audio", ".ogg": "Audio", ".m4a": "Audio",
    ".exe": "Executables", ".msi": "Executables", ".apk": "Executables", ".bat": "Executables",
    ".ttf": "Fonts", ".otf": "Fonts",
}

IGNORED_EXTENSIONS = {".crdownload", ".part", ".tmp", ".download"}
PROTECTED_FILENAMES = {"config.json"}
PROTECTED_PREFIXES = ("stealth_organizer.log", "history.db")

# Keyword-based document typing for dashboard logging (separate from the
# extension-based CATEGORIES used for physical routing above).
DOCUMENT_TYPES = {
    "INVOICE": ["invoice", "bill", "receipt"],
    "CONTRACT": ["contract", "agreement", "nda", "sow"],
    "ASSET": ["mockup", "wireframe", "logo", "design"],
}


def resolve_metadata(filename: str, active_projects: list) -> tuple:
    """Returns (doc_category, project_id, client_id, project_name) based on
    keyword/regex matching of the filename. Does NOT affect where the file
    is physically moved - it's metadata for the dashboard DB log only."""
    name_lower = filename.lower()

    doc_category = "GENERAL"
    for cat, keywords in DOCUMENT_TYPES.items():
        if any(kw in name_lower for kw in keywords):
            doc_category = cat
            break

    project_id, client_id, project_name = None, None, None
    for p in active_projects or []:
        p_name = str(p.get("project_name") or "").lower()
        c_name = str(p.get("client_name") or "").lower()

        # \b enforces whole-word matches so "App" doesn't match "Apple"
        if (p_name and re.search(rf"\b{re.escape(p_name)}\b", name_lower)) or \
           (c_name and re.search(rf"\b{re.escape(c_name)}\b", name_lower)):
            project_id = p.get("project_id")
            client_id = p.get("client_id")
            project_name = p.get("project_name")
            break

    return doc_category, project_id, client_id, project_name

def get_unique_path(target_dir, filepath):
    base_name = filepath.stem
    ext = filepath.suffix
    counter = 1
    new_path = target_dir / filepath.name
    while new_path.exists():
        new_path = target_dir / f"{base_name} ({counter}){ext}"
        counter += 1
    return new_path


def _same_path(first: Path, second: Path) -> bool:
    try:
        return first.resolve() == second.resolve()
    except OSError:
        return first == second


def _is_protected(file_path: Path) -> bool:
    name = file_path.name.lower()
    return name in PROTECTED_FILENAMES or name.startswith(PROTECTED_PREFIXES)


def _matches_ignore_pattern(file_name: str, patterns) -> bool:
    name = file_name.lower()
    return any(fnmatch.fnmatch(name, pattern.lower()) for pattern in patterns)


def _is_hidden_or_system(file_path: Path, stat_result) -> bool:
    if file_path.name.startswith("."):
        return True
    attributes = getattr(stat_result, "st_file_attributes", 0)
    hidden_bits = (
        getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0)
        | getattr(stat, "FILE_ATTRIBUTE_SYSTEM", 0)
    )
    return bool(attributes & hidden_bits)


def _choose_destination(target_dir: Path, source: Path, duplicate_policy: str):
    """Return (destination, overwrite, skip_reason)."""
    destination = target_dir / source.name
    if _same_path(destination, source):
        return None, False, "already in destination"

    if not destination.exists():
        return destination, False, None

    if duplicate_policy == "skip":
        return None, False, "destination already exists"

    if duplicate_policy == "overwrite":
        if destination.is_dir():
            return None, False, "destination path is a directory"
        return destination, True, None

    return get_unique_path(target_dir, source), False, None


def _move_file(source: Path, destination: Path, overwrite: bool) -> None:
    if not overwrite:
        shutil.move(str(source), str(destination))
        return

    # Keep the existing destination recoverable until the new file has
    # actually landed, then remove the backup.
    backup = get_unique_path(destination.parent, destination)
    destination.replace(backup)
    try:
        shutil.move(str(source), str(destination))
    except Exception:
        backup.replace(destination)
        raise
    else:
        try:
            backup.unlink()
        except OSError as e:
            logger.warning(f"Could not remove overwrite backup '{backup}': {e}")


def sort_folder(
    folder,
    use_chronological=True,
    routing_map=None,
    sort_by_extension=False,
    active_projects=None,
    duplicate_policy="rename",
    ignore_patterns=None,
    ignore_hidden=True,
    min_file_age_seconds=10,
):
    folder = Path(folder)
    routing_map = routing_map or {}
    active_projects = active_projects or []
    ignore_patterns = ignore_patterns or []
    actions = []

    # iterdir() only looks at the top layer. We explicitly check is_file()
    # so it completely ignores any existing folders inside Downloads.
    try:
        entries = list(folder.iterdir())
    except OSError as e:
        logger.error(f"Could not scan '{folder}': {e}")
        return actions

    for file in entries:
        try:
            if file.is_symlink() or not file.is_file():
                continue

            if _is_protected(file):
                continue

            ext = file.suffix.lower()
            if ext in IGNORED_EXTENSIONS or not ext:
                continue

            if ignore_patterns and _matches_ignore_pattern(file.name, ignore_patterns):
                logger.info(f"Skipping '{file.name}' - matches an ignore pattern")
                continue

            stat_result = file.stat()

            if ignore_hidden and _is_hidden_or_system(file, stat_result):
                logger.info(f"Skipping '{file.name}' - hidden or system file")
                continue

            if min_file_age_seconds > 0:
                age = time.time() - stat_result.st_mtime
                if age < min_file_age_seconds:
                    logger.info(
                        f"Waiting for '{file.name}' to settle "
                        f"({age:.0f}s < {min_file_age_seconds}s)"
                    )
                    continue

            base_category = CATEGORIES.get(ext, "Others")
            custom_path = routing_map.get(base_category)

            # Build the target path
            if sort_by_extension:
                ext_folder_name = ext.replace(".", "").upper()
                if custom_path:
                    target_dir = Path(custom_path) / ext_folder_name
                else:
                    target_dir = folder / ext_folder_name
            else:
                if custom_path:
                    target_dir = Path(custom_path)
                else:
                    target_dir = folder / base_category

            if use_chronological:
                date_subfolder = datetime.datetime.fromtimestamp(
                    stat_result.st_mtime
                ).strftime("%Y/%B")
                target_dir = target_dir / date_subfolder

            # Resolve dashboard metadata (project/client/doc-type) - this is
            # purely informational and never changes target_dir above.
            doc_category, project_id, client_id, project_name = resolve_metadata(
                file.name, active_projects
            )

            target_dir.mkdir(parents=True, exist_ok=True)
            destination, overwrite, skip_reason = _choose_destination(
                target_dir, file, duplicate_policy
            )
            if skip_reason:
                logger.info(f"Skipping '{file.name}': {skip_reason}")
                continue

            _move_file(file, destination, overwrite)
            actions.append({
                "filename": file.name,
                "source_path": str(file),
                "dest_path": str(destination),
                "file_type": ext,
                "base_category": base_category,
                "doc_category": doc_category,
                "project_id": project_id,
                "client_id": client_id,
                "project_name": project_name,
            })
        except Exception as e:
            # A file can vanish or be locked between the directory listing
            # and the move. Keep processing the rest of the folder.
            logger.error(f"Error organizing '{file.name}': {e}")

    return actions
