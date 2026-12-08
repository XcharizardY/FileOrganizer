import datetime
import fnmatch
import os
import re
import stat
import time
from pathlib import Path

from app_paths import app_data_dir, project_root
from logger_setup import get_logger
from safe_move import PermanentMoveError, move_no_overwrite

logger = get_logger()

CATEGORIES = {
    ".jpg": "Images", ".jpeg": "Images", ".png": "Images", ".gif": "Images",
    ".bmp": "Images", ".webp": "Images", ".svg": "Images", ".heic": "Images",
    ".tif": "Images", ".tiff": "Images",
    ".pdf": "Documents", ".doc": "Documents", ".docx": "Documents",
    ".txt": "Documents", ".rtf": "Documents", ".odt": "Documents",
    ".md": "Documents", ".epub": "Documents",
    ".xls": "Spreadsheets", ".xlsx": "Spreadsheets", ".csv": "Spreadsheets",
    ".ods": "Spreadsheets",
    ".ppt": "Presentations", ".pptx": "Presentations", ".odp": "Presentations",
    ".py": "Code", ".js": "Code", ".ts": "Code", ".html": "Code", ".css": "Code",
    ".cpp": "Code", ".c": "Code", ".h": "Code", ".cs": "Code", ".java": "Code",
    ".json": "Code", ".xml": "Code", ".yaml": "Code", ".yml": "Code",
    ".sql": "Code", ".ipynb": "Code",
    ".zip": "Archives", ".rar": "Archives", ".7z": "Archives",
    ".tar": "Archives", ".gz": "Archives", ".iso": "Archives",
    ".mp4": "Videos", ".mkv": "Videos", ".avi": "Videos", ".mov": "Videos",
    ".wmv": "Videos", ".flv": "Videos", ".webm": "Videos", ".m4v": "Videos",
    ".mp3": "Audio", ".wav": "Audio", ".aac": "Audio", ".flac": "Audio",
    ".ogg": "Audio", ".m4a": "Audio", ".opus": "Audio",
    ".exe": "Executables", ".msi": "Executables", ".apk": "Executables",
    ".bat": "Executables",
    ".ttf": "Fonts", ".otf": "Fonts",
}

# Browsers and download managers use these while a file is incomplete.
IGNORED_EXTENSIONS = {
    ".!qb",
    ".aria2",
    ".crdownload",
    ".download",
    ".opdownload",
    ".part",
    ".tmp",
}
PARTIAL_SUFFIXES = tuple(sorted(IGNORED_EXTENSIONS))

# Only these suffixes are treated as one extension. Otherwise a.tar.gz would
# become "a.tar (1).gz" instead of "a (1).tar.gz".
COMPOUND_SUFFIXES = (
    ".tar.bz2",
    ".tar.gz",
    ".tar.lz",
    ".tar.xz",
    ".tar.zst",
)

WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

# Keyword-based document typing for dashboard logging (separate from the
# extension-based CATEGORIES used for physical routing above).
DOCUMENT_TYPES = {
    "INVOICE": {"invoice", "bill", "receipt"},
    "CONTRACT": {"contract", "agreement", "nda", "sow"},
    "ASSET": {"mockup", "wireframe", "logo", "design"},
}


def _whole_word_match(needle: str, haystack: str) -> bool:
    """Match a token while treating underscores as separators.

    ``\\b`` considers ``_`` a word character, so "Acme" never matched
    "Acme_Invoice_001.pdf". Underscores (and any other non-alphanumeric
    character) are boundaries here.
    """
    if not needle:
        return False
    pattern = rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])"
    return bool(re.search(pattern, haystack))


def resolve_metadata(filename: str, active_projects: list) -> tuple:
    """Returns (doc_category, project_id, client_id, project_name) based on
    keyword/regex matching of the filename. Does NOT affect where the file
    is physically moved - it's metadata for the dashboard DB log only."""
    name_lower = filename.lower()
    tokens = set(re.split(r"[^a-z0-9]+", name_lower))

    doc_category = "GENERAL"
    for category, keywords in DOCUMENT_TYPES.items():
        if tokens.intersection(keywords):
            doc_category = category
            break

    project_matches = []
    client_matches = []
    for project in active_projects or []:
        project_name = str(project.get("project_name") or "").lower()
        client_name = str(project.get("client_name") or "").lower()

        if project_name and _whole_word_match(project_name, name_lower):
            project_matches.append(project)
        elif client_name and _whole_word_match(client_name, name_lower):
            client_matches.append(project)

    # Prefer a project-name match. A client match is only used when it
    # identifies exactly one project; otherwise the file is left unassigned
    # rather than arbitrarily attributed to the first database row.
    if len(project_matches) == 1:
        chosen = project_matches[0]
    elif not project_matches and len(client_matches) == 1:
        chosen = client_matches[0]
    else:
        chosen = None

    if chosen is None:
        return doc_category, None, None, None
    return (
        doc_category,
        chosen.get("project_id"),
        chosen.get("client_id"),
        chosen.get("project_name"),
    )


def _split_suffix(name: str) -> tuple[str, str]:
    lower = name.lower()
    for suffix in COMPOUND_SUFFIXES:
        if lower.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)], name[-len(suffix):]
    path = Path(name)
    if path.suffix and path.stem:
        return path.stem, path.suffix
    return name, ""


def get_unique_path(target_dir, filepath, reserved=None):
    reserved = reserved or set()
    filepath = Path(filepath)
    base_name, ext = _split_suffix(filepath.name)
    counter = 1
    new_path = target_dir / filepath.name
    while new_path.exists() or new_path in reserved:
        new_path = target_dir / f"{base_name} ({counter}){ext}"
        counter += 1
    return new_path


def sanitize_folder_name(name: str) -> str:
    """Make a value safe to use as a Windows folder name."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name))
    cleaned = cleaned.rstrip(" .")
    if not cleaned:
        return "Others"
    if cleaned.upper().split(".")[0] in WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def _same_path(first: Path, second: Path) -> bool:
    try:
        return first.resolve() == second.resolve()
    except OSError:
        return first == second


def _normalized(path) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _is_protected(file_path: Path) -> bool:
    """Protect only the app's exact data files, not every file with that name.

    A downloaded ``config.json`` is a normal user file. Only the config,
    history and log files owned by this app are untouchable.
    """
    candidate = _normalized(file_path)
    data_dir = _normalized(app_data_dir())
    if candidate == data_dir or candidate.startswith(data_dir + os.sep):
        return True

    legacy_root = _normalized(project_root())
    for name in ("config.json", "history.db", "stealth_organizer.log"):
        protected = os.path.join(legacy_root, name)
        if candidate == protected or candidate.startswith(protected + "."):
            return True
        if candidate.startswith(protected + "-"):  # history.db-wal / -shm
            return True
    return False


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


def _has_partial_sibling(file_path: Path) -> bool:
    for suffix in PARTIAL_SUFFIXES:
        if Path(f"{file_path}{suffix}").exists() or file_path.with_name(
            f"{file_path.name}{suffix}"
        ).exists():
            return True
    return False


def _choose_destination(target_dir: Path, source: Path, duplicate_policy: str,
                        reserved=None):
    """Return (destination, overwrite, skip_reason)."""
    reserved = reserved or set()
    destination = target_dir / source.name
    if _same_path(destination, source):
        return None, False, "already in destination"

    if not destination.exists() and destination not in reserved:
        return destination, False, None

    if duplicate_policy == "skip":
        return None, False, "destination already exists"

    if duplicate_policy == "overwrite":
        if destination.exists() and destination.is_dir():
            return None, False, "destination path is a directory"
        if destination in reserved:
            return None, False, "destination already reserved in this scan"
        return destination, True, None

    return get_unique_path(target_dir, source, reserved), False, None


def _move_file(source: Path, destination: Path, overwrite: bool):
    """Move and return the backup path when an old destination was replaced."""
    if not overwrite:
        move_no_overwrite(source, destination)
        return None

    backup = None
    if destination.exists():
        if destination.is_dir():
            raise IsADirectoryError(f"Destination is a directory: {destination}")
        backup = get_unique_path(destination.parent, destination)
        os.rename(destination, backup)

    try:
        move_no_overwrite(source, destination)
    except BaseException:
        if backup is not None and backup.exists() and not destination.exists():
            os.rename(backup, destination)
        raise
    return backup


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
    should_attempt=None,
    is_stable=None,
    on_moved=None,
    on_error=None,
    dry_run=False,
):
    folder = Path(folder)
    routing_map = routing_map or {}
    ignore_patterns = ignore_patterns or []
    actions = []
    reserved = set()

    def projects():
        nonlocal active_projects
        if callable(active_projects):
            active_projects = active_projects() or []
        return active_projects or []

    # iterdir() only looks at the top layer. os.scandir() lets us use the
    # stat data Windows already returned with the directory listing.
    try:
        entries = list(os.scandir(folder))
    except OSError as e:
        logger.error(f"Could not scan '{folder}': {e}")
        return actions

    for entry in entries:
        file = Path(entry.path)
        try:
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                continue

            if should_attempt is not None and not should_attempt(str(file)):
                # Inside a retry backoff or an undo exclusion. Skip quietly.
                continue

            if _is_protected(file):
                continue

            ext = file.suffix.lower()
            if ext in IGNORED_EXTENSIONS or not ext:
                continue

            if _has_partial_sibling(file):
                logger.debug(
                    f"Skipping '{file.name}' - a partial download sibling exists"
                )
                continue

            if ignore_patterns and _matches_ignore_pattern(file.name, ignore_patterns):
                logger.debug(f"Skipping '{file.name}' - matches an ignore pattern")
                continue

            stat_result = entry.stat(follow_symlinks=False)

            if ignore_hidden and _is_hidden_or_system(file, stat_result):
                logger.debug(f"Skipping '{file.name}' - hidden or system file")
                continue

            if is_stable is not None:
                if not is_stable(file, stat_result):
                    logger.debug(f"Waiting for '{file.name}' to stop changing")
                    continue
            elif min_file_age_seconds > 0:
                age = time.time() - stat_result.st_mtime
                if age < min_file_age_seconds:
                    logger.debug(
                        f"Waiting for '{file.name}' to settle "
                        f"({age:.0f}s < {min_file_age_seconds}s)"
                    )
                    continue

            base_category = CATEGORIES.get(ext, "Others")
            custom_path = routing_map.get(base_category)

            # Build the target path
            if sort_by_extension:
                ext_folder_name = sanitize_folder_name(ext.replace(".", "").upper())
                target_dir = Path(custom_path) / ext_folder_name if custom_path else folder / ext_folder_name
            else:
                target_dir = Path(custom_path) if custom_path else folder / sanitize_folder_name(base_category)

            if use_chronological:
                date_subfolder = datetime.datetime.fromtimestamp(
                    stat_result.st_mtime
                ).strftime("%Y/%m-%B")
                target_dir = target_dir / date_subfolder

            # Resolve dashboard metadata (project/client/doc-type) - this is
            # purely informational and never changes target_dir above.
            doc_category, project_id, client_id, project_name = resolve_metadata(
                file.name, projects()
            )

            if not dry_run:
                target_dir.mkdir(parents=True, exist_ok=True)

            destination, overwrite, skip_reason = _choose_destination(
                target_dir, file, duplicate_policy, reserved
            )
            if skip_reason:
                logger.debug(f"Skipping '{file.name}': {skip_reason}")
                continue

            backup_path = None
            if dry_run:
                reserved.add(destination)
            else:
                for _attempt in range(5):
                    try:
                        backup_path = _move_file(file, destination, overwrite)
                        break
                    except FileExistsError:
                        # The target appeared after the exists() check. Rename
                        # policy picks a fresh name; overwrite policy takes a
                        # fresh backup and tries again.
                        if duplicate_policy == "overwrite":
                            continue
                        destination = get_unique_path(
                            target_dir, file, reserved
                        )
                    except BaseException:
                        raise
                else:
                    raise OSError(
                        f"Could not find a free destination for '{file.name}'"
                    )
                reserved.add(destination)

            action = {
                "filename": file.name,
                "source_path": str(file),
                "dest_path": str(destination),
                "file_type": ext,
                "base_category": base_category,
                "doc_category": doc_category,
                "project_id": project_id,
                "client_id": client_id,
                "project_name": project_name,
                "overwrite": bool(overwrite),
                "backup_path": str(backup_path) if backup_path else None,
                "dry_run": bool(dry_run),
            }
            actions.append(action)
            if on_moved is not None and not dry_run:
                try:
                    on_moved(action)
                except Exception as callback_error:  # noqa: BLE001
                    # A bookkeeping failure must never prevent other files
                    # from being organized.
                    logger.error(
                        f"Move callback failed for '{file.name}': {callback_error}"
                    )
        except PermanentMoveError as e:
            logger.error(f"Cannot organize '{file.name}': {e}")
            if on_error is not None:
                try:
                    on_error(file, e)
                except Exception as callback_error:  # noqa: BLE001
                    logger.error(
                        f"Error callback failed for '{file.name}': "
                        f"{callback_error}"
                    )
        except Exception as e:  # noqa: BLE001
            # A file can vanish or be locked between the directory listing
            # and the move. Keep processing the rest of the folder.
            if on_error is not None:
                try:
                    on_error(file, e)
                except Exception as callback_error:  # noqa: BLE001
                    logger.error(
                        f"Error callback failed for '{file.name}': "
                        f"{callback_error}"
                    )
            else:
                logger.error(f"Error organizing '{file.name}': {e}")

    return actions
