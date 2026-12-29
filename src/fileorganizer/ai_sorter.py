import contextlib
import datetime
import fnmatch
import hashlib
import os
import re
import stat
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from functools import partial
from pathlib import Path
from typing import Any

from .app_paths import (
    CRASH_LOG_FILENAME,
    LEGACY_CRASH_LOG_FILENAME,
    LEGACY_LOG_FILENAME,
    LOG_FILENAME,
    app_data_dir,
    backups_dir,
    legacy_app_data_dir,
    legacy_local_app_data_dir,
    local_app_data_dir,
    project_root,
)
from .file_types import CATEGORY_SET, normalize_extension
from .logger_setup import get_logger
from .safe_move import PermanentMoveError, move_no_overwrite

logger = get_logger()

# Timestamps a little ahead of the system clock are normal on FAT-formatted
# drives and after syncing from another time zone. Larger values usually mean
# a file was deliberately future-dated; do not organize it until the clock
# catches up, otherwise it skips the settle check and lands in a future year.
FUTURE_MTIME_TOLERANCE_SECONDS = 2.0

# NTFS limits a single filename component to 255 UTF-16 code units. Python's
# len() counts code points, so emoji and other non-BMP characters need the
# encoded length instead.
MAX_FILENAME_UNITS = 255
CHRONOLOGICAL_UNKNOWN_FOLDER = "Unknown date"

# Files On-Demand placeholders are not local content. Reading one can trigger
# a download, so these attributes are used to leave them alone unless the user
# explicitly opts in. Python's stat module does not expose the two RECALL bits
# on all supported versions, so define them from the Windows SDK values.
FILE_ATTRIBUTE_OFFLINE = getattr(stat, "FILE_ATTRIBUTE_OFFLINE", 0x00001000)
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x00040000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000
CLOUD_ONLY_ATTRIBUTES = (
    FILE_ATTRIBUTE_OFFLINE
    | FILE_ATTRIBUTE_RECALL_ON_OPEN
    | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)

# The watcher rescans every five seconds. Logging every skipped file on every
# scan filled the 2 MB log within hours on a normal Downloads folder, so each
# distinct (path, reason) pair is logged once and then only at DEBUG level.
SKIP_LOG_LIMIT = 4096
_skip_log_seen: OrderedDict[tuple[str, str], None] = OrderedDict()
_skip_log_lock = threading.Lock()


def reset_skip_log_cache() -> None:
    """Forget previously logged skips (used by tests)."""
    with _skip_log_lock:
        _skip_log_seen.clear()


def _log_skip(file_path: Path, reason: str, *, warning: bool = False) -> None:
    key = (os.path.normcase(os.path.abspath(str(file_path))), reason)
    with _skip_log_lock:
        seen = key in _skip_log_seen
        if seen:
            _skip_log_seen.move_to_end(key)
        else:
            _skip_log_seen[key] = None
            while len(_skip_log_seen) > SKIP_LOG_LIMIT:
                _skip_log_seen.popitem(last=False)
    if seen:
        logger.debug("Skipping '%s': %s", file_path.name, reason)
    else:
        log = logger.warning if warning else logger.info
        log("Skipping '%s': %s", file_path.name, reason)


class SortingAborted(RuntimeError):
    """Raised when a scan must stop immediately (pause, quit, or no history)."""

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
    ".!ut",
    ".aria2",
    ".bc!",
    ".crdownload",
    ".download",
    ".fdmdownload",
    ".opdownload",
    ".part",
    ".partial",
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

# Arabic diacritics (harakat), Quranic marks, and tatweel are not letters.
# Removing them lets a vocalized name match the same name written plainly.
_ARABIC_MARKS = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]")
_LETTER_VARIANTS = str.maketrans(
    {
        "\u0623": "\u0627",  # alef with hamza above -> alef
        "\u0625": "\u0627",  # alef with hamza below -> alef
        "\u0622": "\u0627",  # alef with madda -> alef
        "\u0671": "\u0627",  # alef wasla -> alef
        "\u0649": "\u064a",  # alef maksura -> yeh
        "\u0629": "\u0647",  # teh marbuta -> heh
    }
)


def build_extension_map(
    overrides: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Merge built-in file types with user overrides from Settings.

    Overrides are normalized again so a hand-edited config file cannot create
    an invalid extension folder or route a file to a non-existent category.
    """
    merged = dict(CATEGORIES)
    for raw_extension, category in (overrides or {}).items():
        extension = normalize_extension(raw_extension)
        if extension and category in CATEGORY_SET:
            merged[extension] = category
    # A compound archive is one logical extension. Unless the user maps the
    # whole suffix explicitly, inherit the category of its final component.
    for suffix in COMPOUND_SUFFIXES:
        merged.setdefault(suffix, merged.get(Path(suffix).suffix, "Archives"))
    return merged


def _tokens(value: str) -> tuple[str, ...]:
    """Split a name into case-folded tokens using Unicode word boundaries.

    ``\\W`` treats Arabic, Hebrew, and other non-Latin letters as word
    characters, so a project called "مشروع النور" matches
    "تقرير_مشروع_النور.pdf" as well as Latin names match underscores and
    spaces. Combining Arabic marks and tatweel are removed first so
    vocalized spellings compare equal to plain ones.
    """
    normalized = unicodedata.normalize("NFKC", str(value)).casefold()
    normalized = _ARABIC_MARKS.sub("", normalized).translate(_LETTER_VARIANTS)
    return tuple(
        token for token in re.split(r"[\W_]+", normalized, flags=re.UNICODE) if token
    )


def _contains_tokens(needle: str, haystack: str) -> bool:
    """Return True when every token of ``needle`` appears in order."""
    needle_tokens = _tokens(needle)
    if not needle_tokens:
        return False
    haystack_tokens = _tokens(haystack)
    width = len(needle_tokens)
    return any(
        haystack_tokens[index:index + width] == needle_tokens
        for index in range(len(haystack_tokens) - width + 1)
    )


def _whole_word_match(needle: str, haystack: str) -> bool:
    """Backward-compatible alias used by older callers and tests."""
    return _contains_tokens(needle, haystack)


def resolve_metadata(
    filename: str,
    active_projects: list[dict[str, Any]],
) -> tuple[str, Any, Any, Any]:
    """Returns (doc_category, project_id, client_id, project_name) based on
    keyword/regex matching of the filename. Does NOT affect where the file
    is physically moved - it's metadata for the dashboard DB log only."""
    name_lower = filename.casefold()
    tokens = set(_tokens(filename))

    doc_category = "GENERAL"
    for category, keywords in DOCUMENT_TYPES.items():
        if tokens.intersection(keywords):
            doc_category = category
            break

    project_matches = []
    client_matches = []
    for project in active_projects or []:
        project_name = str(project.get("project_name") or "")
        client_name = str(project.get("client_name") or "")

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


def _split_suffix(
    name: str,
    compound_suffixes: Iterable[str] | None = None,
) -> tuple[str, str]:
    """Split a filename into stem and extension, preserving known compounds."""
    lower = name.lower()
    suffixes = compound_suffixes if compound_suffixes is not None else COMPOUND_SUFFIXES
    for suffix in sorted(
        {str(item).lower() for item in suffixes if str(item).startswith(".")},
        key=len,
        reverse=True,
    ):
        if lower.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)], name[-len(suffix):]
    path = Path(name)
    if path.suffix and path.stem:
        return path.stem, path.suffix
    return name, ""


def _extension_for(
    file_name: str,
    category_map: Mapping[str, str],
) -> str:
    """Return the longest configured extension that matches the filename.

    This is what makes custom compound extensions such as ``.tar.gz`` work for
    both category lookup and duplicate renaming. A file merely named ``.gz``
    falls back to its normal single suffix.
    """
    lower = file_name.lower()
    matches = [
        extension
        for extension in category_map
        if lower.endswith(extension) and len(lower) > len(extension)
    ]
    if matches:
        return max(matches, key=len)
    return Path(file_name).suffix.lower()


def _format_mtime(mtime: float) -> str:
    """Format an mtime for logs, falling back to a raw value if needed."""
    try:
        return datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return repr(mtime)


def _chronological_subfolder(mtime: float) -> str:
    """Format an mtime, falling back when the platform cannot represent it."""
    try:
        return datetime.datetime.fromtimestamp(mtime).strftime("%Y/%m-%B")
    except (OverflowError, OSError, ValueError):
        logger.info(
            "Modification time %r is outside the supported date range; "
            "using '%s'",
            mtime,
            CHRONOLOGICAL_UNKNOWN_FOLDER,
        )
        return CHRONOLOGICAL_UNKNOWN_FOLDER


def _utf16_units(value: str) -> int:
    """Return the number of UTF-16 code units Windows counts for a name."""
    return len(value.encode("utf-16-le", "surrogatepass")) // 2


def _fit_unique_filename(base_name: str, extension: str, counter: int) -> str:
    """Build a ``name (counter).ext`` that fits the NTFS component limit."""
    marker = f" ({counter})"
    budget = MAX_FILENAME_UNITS - _utf16_units(marker) - _utf16_units(extension)
    if budget < 1:
        raise OSError(
            "The file extension is too long to create a unique filename: "
            f"{extension!r}"
        )

    stem = base_name
    while stem and _utf16_units(stem) > budget:
        # Remove one code point at a time so a surrogate pair is never split.
        stem = stem[:-1]
    # Windows does not allow a component to end with a space or a period.
    stem = stem.rstrip(" .")
    if not stem:
        stem = "file"
        while stem and _utf16_units(stem) > budget:
            stem = stem[:-1]
    return f"{stem}{marker}{extension}"


def get_unique_path(
    target_dir: str | os.PathLike,
    filepath: str | os.PathLike,
    reserved: set[Path] | None = None,
    compound_suffixes: Iterable[str] | None = None,
) -> Path:
    reserved = reserved or set()
    target_dir = Path(target_dir)
    filepath = Path(filepath)
    base_name, ext = _split_suffix(filepath.name, compound_suffixes)
    counter = 1
    new_path = target_dir / filepath.name
    while os.path.lexists(new_path) or new_path in reserved:
        new_path = target_dir / _fit_unique_filename(base_name, ext, counter)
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


def _normalized(path: str | os.PathLike) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _is_protected(file_path: Path) -> bool:
    """Protect only the app's exact data files, not every file with that name.

    A downloaded ``config.json`` is a normal user file. Only the config,
    history and log files owned by this app are untouchable.
    """
    candidate = _normalized(file_path)
    for data_dir in (
        app_data_dir(),
        local_app_data_dir(),
        legacy_app_data_dir(),
        legacy_local_app_data_dir(),
    ):
        normalized_dir = _normalized(data_dir)
        if candidate == normalized_dir or candidate.startswith(
            normalized_dir + os.sep
        ):
            return True

    legacy_root = _normalized(project_root())
    for name in (
        "config.json",
        "history.db",
        LOG_FILENAME,
        CRASH_LOG_FILENAME,
        LEGACY_LOG_FILENAME,
        LEGACY_CRASH_LOG_FILENAME,
    ):
        protected = os.path.join(legacy_root, name)
        if candidate == protected or candidate.startswith(protected + "."):
            return True
        if candidate.startswith(protected + "-"):  # history.db-wal / -shm
            return True
    return False


def _matches_ignore_pattern(
    file_name: str,
    patterns: Iterable[str],
) -> bool:
    name = file_name.lower()
    return any(fnmatch.fnmatch(name, pattern.lower()) for pattern in patterns)


def _is_hidden_or_system(
    file_path: Path,
    stat_result: os.stat_result,
) -> bool:
    if file_path.name.startswith("."):
        return True
    attributes = getattr(stat_result, "st_file_attributes", 0)
    hidden_bits = (
        getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0)
        | getattr(stat, "FILE_ATTRIBUTE_SYSTEM", 0)
    )
    return bool(attributes & hidden_bits)


def _is_cloud_only(stat_result: os.stat_result) -> bool:
    """Return True for an offline/cloud placeholder that may hydrate on read."""
    attributes = getattr(stat_result, "st_file_attributes", 0)
    return bool(attributes & CLOUD_ONLY_ATTRIBUTES)


def _is_cloud_only_path(file_path: Path) -> bool:
    try:
        return _is_cloud_only(file_path.stat())
    except OSError:
        return False


def _has_partial_sibling(file_path: Path) -> bool:
    return any(
        file_path.with_name(f"{file_path.name}{suffix}").exists()
        for suffix in PARTIAL_SUFFIXES
    )


def _choose_destination(
    target_dir: Path,
    source: Path,
    duplicate_policy: str,
    reserved: set[Path] | None = None,
    compound_suffixes: Iterable[str] | None = None,
    skip_cloud_only: bool = True,
) -> tuple[Path | None, bool, str | None]:
    """Return (destination, overwrite, skip_reason)."""
    reserved = reserved or set()
    destination = target_dir / source.name
    if _same_path(destination, source):
        return None, False, "already in destination"

    if not os.path.lexists(destination) and destination not in reserved:
        return destination, False, None

    if duplicate_policy == "skip":
        return None, False, "destination already exists"

    if duplicate_policy == "overwrite":
        if destination.is_symlink():
            return None, False, "destination path is a symlink"
        if destination.exists() and destination.is_dir():
            return None, False, "destination path is a directory"
        if os.path.lexists(destination) and not destination.exists():
            return None, False, "destination path already exists"
        if skip_cloud_only and _is_cloud_only_path(destination):
            # Hashing the old destination for the undo backup would download
            # this placeholder, so leave it for the user to pin or replace.
            return None, False, "destination is a cloud-only placeholder"
        if destination in reserved:
            return None, False, "destination already reserved in this scan"
        return destination, True, None

    return (
        get_unique_path(
            target_dir, source, reserved, compound_suffixes=compound_suffixes
        ),
        False,
        None,
    )


def _move_file(
    source: Path,
    destination: Path,
    overwrite: bool,
    compound_suffixes: Iterable[str] | None = None,
    on_backup_planned: Callable[[Path], None] | None = None,
) -> Path | None:
    """Move and return the backup path when an old destination was replaced."""
    if not overwrite:
        move_no_overwrite(source, destination)
        return None

    backup = None
    if destination.exists():
        if destination.is_dir():
            raise IsADirectoryError(f"Destination is a directory: {destination}")
        backup_key = hashlib.sha256(
            os.path.normcase(os.path.abspath(str(destination))).encode("utf-8")
        ).hexdigest()
        backup_dir = backups_dir() / backup_key
        backup_dir.mkdir(parents=True, exist_ok=True)
        try:
            for _attempt in range(5):
                candidate = get_unique_path(
                    backup_dir,
                    destination,
                    compound_suffixes=compound_suffixes,
                )
                try:
                    if on_backup_planned is not None:
                        on_backup_planned(candidate)
                    move_no_overwrite(destination, candidate)
                    backup = candidate
                    break
                except FileExistsError:
                    continue
            else:
                raise OSError(
                    f"Could not create backup for '{destination}'"
                )
        except BaseException:
            if backup is None:
                with contextlib.suppress(OSError):
                    backup_dir.rmdir()
            raise

    try:
        move_no_overwrite(source, destination)
    except BaseException:
        if backup is not None and backup.exists() and not destination.exists():
            move_no_overwrite(backup, destination)
        raise
    return backup


def sort_folder(
    folder: str | os.PathLike,
    use_chronological: bool = True,
    routing_map: Mapping[str, str] | None = None,
    extension_map: Mapping[str, str] | None = None,
    sort_by_extension: bool = False,
    active_projects: list[dict[str, Any]] | Callable[[], list[dict[str, Any]]] | None = None,
    duplicate_policy: str = "rename",
    ignore_patterns: Iterable[str] | None = None,
    ignore_hidden: bool = True,
    skip_cloud_only: bool = True,
    min_file_age_seconds: int = 10,
    should_attempt: Callable[[str], bool] | None = None,
    is_stable: Callable[[Path, os.stat_result], bool] | None = None,
    on_before_move: Callable[[dict[str, Any]], None] | None = None,
    on_backup_planned: Callable[[dict[str, Any], Path], None] | None = None,
    on_move_failed: Callable[[dict[str, Any], BaseException], None] | None = None,
    on_moved: Callable[[dict[str, Any]], None] | None = None,
    on_error: Callable[[Path, BaseException], None] | None = None,
    on_folder_error: Callable[[Path, OSError], None] | None = None,
    on_folder_scanned: Callable[[Path], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    dry_run: bool = False,
    preview_destinations: set[Path] | None = None,
) -> list[dict[str, Any]]:
    folder = Path(folder)
    routing_map = routing_map or {}
    ignore_patterns = ignore_patterns or []
    category_map = build_extension_map(extension_map)
    compound_suffixes = tuple(category_map)
    actions: list[dict[str, Any]] = []
    # Earlier folders in a preview have not created their destinations yet.
    # In overwrite mode they behave like existing files, not same-scan skips.
    reserved: set[Path] = set()
    if dry_run and preview_destinations and duplicate_policy != "overwrite":
        reserved.update(preview_destinations)

    def stopped() -> bool:
        return should_stop is not None and should_stop()

    def projects() -> list[dict[str, Any]]:
        nonlocal active_projects
        if callable(active_projects):
            active_projects = active_projects() or []
        return active_projects or []

    if stopped():
        return actions

    # iterdir() only looks at the top layer. os.scandir() lets us use the
    # stat data Windows already returned with the directory listing.
    try:
        entries = list(os.scandir(folder))
    except OSError as e:
        logger.debug("Folder scan deferred for '%s': %s", folder, e)
        if on_folder_error is not None:
            try:
                on_folder_error(folder, e)
            except Exception as callback_error:  # noqa: BLE001
                logger.error(
                    f"Folder-error callback failed for '{folder}': "
                    f"{callback_error}"
                )
        return actions

    if on_folder_scanned is not None:
        on_folder_scanned(folder)

    for entry in entries:
        if stopped():
            logger.info(f"Scan of '{folder}' stopped before all files were handled")
            break

        file = Path(entry.path)
        try:
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                continue

            if should_attempt is not None and not should_attempt(str(file)):
                # Inside a retry backoff or an undo exclusion. Skip quietly.
                continue

            if _is_protected(file):
                continue

            ext = _extension_for(file.name, category_map)
            last_suffix = file.suffix.lower()
            if last_suffix in IGNORED_EXTENSIONS:
                _log_skip(file, "incomplete or temporary file type")
                continue
            if not ext:
                _log_skip(file, "no matching file type")
                continue

            if _has_partial_sibling(file):
                _log_skip(file, "a partial download sibling exists")
                continue

            if ignore_patterns and _matches_ignore_pattern(file.name, ignore_patterns):
                _log_skip(file, "matches an ignore pattern")
                continue

            stat_result = entry.stat(follow_symlinks=False)

            if stat_result.st_mtime > time.time() + FUTURE_MTIME_TOLERANCE_SECONDS:
                _log_skip(
                    file,
                    "future-dated file (mtime "
                    f"{_format_mtime(stat_result.st_mtime)})",
                    warning=True,
                )
                continue

            if ignore_hidden and _is_hidden_or_system(file, stat_result):
                _log_skip(file, "hidden or system file")
                continue

            if skip_cloud_only and _is_cloud_only(stat_result):
                _log_skip(file, "cloud-only OneDrive/placeholder file")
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

            base_category = category_map.get(ext, "Others")
            custom_path = routing_map.get(base_category)

            # Build the target path
            if sort_by_extension:
                ext_folder_name = sanitize_folder_name(
                    ext.lstrip(".").replace(".", "_").upper()
                )
                target_dir = Path(custom_path) / ext_folder_name if custom_path else folder / ext_folder_name
            else:
                target_dir = Path(custom_path) if custom_path else folder / sanitize_folder_name(base_category)

            if use_chronological:
                date_subfolder = _chronological_subfolder(stat_result.st_mtime)
                target_dir = target_dir / date_subfolder

            # Resolve dashboard metadata (project/client/doc-type) - this is
            # purely informational and never changes target_dir above. The
            # project list is fetched lazily, so a folder with no candidates
            # never touches the dashboard database.
            doc_category, project_id, client_id, project_name = resolve_metadata(
                file.name, projects()
            )

            if not dry_run:
                target_dir.mkdir(parents=True, exist_ok=True)

            destination, overwrite, skip_reason = _choose_destination(
                target_dir,
                file,
                duplicate_policy,
                reserved,
                compound_suffixes=compound_suffixes,
                skip_cloud_only=skip_cloud_only,
            )
            if skip_reason or destination is None:
                _log_skip(file, skip_reason or "no destination available")
                continue

            if dry_run and duplicate_policy == "overwrite" and preview_destinations and destination in preview_destinations:
                overwrite = True

            action: dict[str, Any] = {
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
                "backup_path": None,
                "dry_run": bool(dry_run),
            }

            backup_path = None
            if dry_run:
                reserved.add(destination)
            else:

                def notify_move_failed(
                    error: BaseException,
                    _action: dict[str, Any] = action,
                    _file_name: str = file.name,
                ) -> None:
                    if on_move_failed is None:
                        return
                    try:
                        on_move_failed(_action, error)
                    except Exception as callback_error:  # noqa: BLE001
                        logger.error(
                            f"Move-failure callback failed for "
                            f"'{_file_name}': {callback_error}"
                        )

                if on_before_move is not None:
                    try:
                        on_before_move(action)
                    except SortingAborted as move_error:
                        # The watcher writes a PENDING history row before this
                        # callback. An abort here means no move happened, so
                        # let it cancel that row instead of leaving it behind.
                        if action.get("history_id") is not None:
                            notify_move_failed(move_error)
                        raise
                try:
                    for _attempt in range(5):
                        try:
                            backup_path = _move_file(
                                file,
                                destination,
                                overwrite,
                                compound_suffixes=compound_suffixes,
                                on_backup_planned=(
                                    partial(on_backup_planned, action)
                                    if on_backup_planned is not None
                                    else None
                                ),
                            )
                            break
                        except FileExistsError:
                            # The target appeared after the exists() check.
                            # Rename policy picks a fresh name; overwrite
                            # policy takes a fresh backup and tries again.
                            if duplicate_policy == "overwrite":
                                continue
                            destination = get_unique_path(
                                target_dir,
                                file,
                                reserved,
                                compound_suffixes=compound_suffixes,
                            )
                            action["dest_path"] = str(destination)
                    else:
                        raise OSError(
                            f"Could not find a free destination for '{file.name}'"
                        )
                except SortingAborted as move_error:
                    # An abort from on_backup_planned (or another pre-move
                    # callback) happens before the source is moved. Cancel the
                    # PENDING row that on_before_move created.
                    if action.get("history_id") is not None:
                        notify_move_failed(move_error)
                    raise
                except BaseException as move_error:
                    notify_move_failed(move_error)
                    raise
                reserved.add(destination)

            action["backup_path"] = str(backup_path) if backup_path else None
            actions.append(action)
            if on_moved is not None and not dry_run:
                try:
                    on_moved(action)
                except SortingAborted:
                    raise
                except Exception as callback_error:  # noqa: BLE001
                    # A bookkeeping failure must never prevent other files
                    # from being organized. History is written before the
                    # move, so a completed move still has an undo record.
                    logger.error(
                        f"Move callback failed for '{file.name}': {callback_error}"
                    )
        except SortingAborted:
            raise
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
