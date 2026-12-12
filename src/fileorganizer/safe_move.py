"""Move files without ever overwriting an existing destination.

``shutil.move`` is deliberately not used for organizing: on Windows it falls
back to copy-then-delete, and if the delete fails both copies remain. It also
overwrites an existing destination when the source lives on another volume.
These helpers instead create the destination exclusively, verify the copy,
and remove the source only after the destination is safely in place.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import shutil
import stat
import tempfile

from .logger_setup import get_logger

logger = get_logger()

# Windows still fails many operations for paths at or beyond MAX_PATH unless
# long-path support is explicitly enabled. Detect it up front so the caller
# can report a permanent failure instead of retrying forever.
MAX_WINDOWS_PATH = 260


class PermanentMoveError(OSError):
    """A move that will not succeed by simply retrying (e.g. path too long)."""


def _checked_path(path: str | os.PathLike) -> str:
    value = os.fspath(path)
    if (
        os.name == "nt"
        and len(value) >= MAX_WINDOWS_PATH
        and not value.startswith("\\\\?\\")
    ):
        raise PermanentMoveError(
            f"Path is too long for Windows ({len(value)} characters): "
            f"{value}"
        )
    return value


def _ensure_absent(destination: str) -> None:
    if os.path.lexists(destination):
        raise FileExistsError(errno.EEXIST, "Destination already exists", destination)


def remove_file(path: str | os.PathLike) -> None:
    """Remove a file, clearing a read-only attribute on Windows if needed.

    Files copied with ``shutil.copystat`` can inherit the read-only bit. A
    failed cleanup must not leave duplicate copies or an unrecoverable backup,
    so retry once after making the file writable.
    """
    target = os.fspath(path)
    try:
        os.unlink(target)
    except PermissionError:
        os.chmod(target, stat.S_IWRITE)
        os.unlink(target)


def _remove_if_present(path: str) -> None:
    if os.path.exists(path):
        with contextlib.suppress(OSError):
            remove_file(path)


def _same_volume(source: str, destination: str) -> bool:
    try:
        return os.stat(source).st_dev == os.stat(os.path.dirname(destination)).st_dev
    except OSError:
        return False


def _link_or_rename_exclusive(source: str, destination: str) -> None:
    """Atomically create ``destination`` from ``source``, failing if it exists.

    Windows ``os.rename`` already refuses an existing destination. POSIX
    ``os.rename`` overwrites, so a hard link is used there instead.
    """
    if os.name == "nt":
        os.rename(source, destination)
        return

    _hard_link_then_unlink(source, destination)


def _hard_link_then_unlink(source: str, destination: str) -> None:
    """Create a destination hard link and roll it back if source removal fails."""
    os.link(source, destination)
    try:
        os.unlink(source)
    except OSError:
        try:
            os.unlink(destination)
        except OSError as cleanup_error:
            logger.error(
                f"Could not remove destination link '{destination}' "
                f"after source deletion failed: {cleanup_error}"
            )
        raise


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as file_handle:
        for chunk in iter(lambda: file_handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_to_temp(source: str, destination: str) -> str:
    """Copy and verify content before allowing the source to be removed."""
    parent = os.path.dirname(destination) or "."
    handle, temp_path = tempfile.mkstemp(
        prefix=".fileorganizer-", suffix=".tmp", dir=parent
    )
    try:
        before = os.stat(source, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode):
            raise OSError(errno.EINVAL, "Source is not a regular file", source)
        copied_digest = hashlib.sha256()
        with os.fdopen(handle, "wb") as temp_handle:
            with open(source, "rb") as source_handle:
                for chunk in iter(
                    lambda: source_handle.read(1024 * 1024), b""
                ):
                    copied_digest.update(chunk)
                    temp_handle.write(chunk)
            temp_handle.flush()
            os.fsync(temp_handle.fileno())

        after = os.stat(source, follow_symlinks=False)
        copied_size = os.path.getsize(temp_path)
        if (
            not stat.S_ISREG(after.st_mode)
            or before.st_dev != after.st_dev
            or before.st_ino != after.st_ino
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_size != copied_size
            # Re-read the source so a file changed during the copy is caught
            # even if its metadata was preserved. This costs one extra pass
            # over the source but is the only content-level guarantee.
            or _sha256_file(source) != copied_digest.hexdigest()
        ):
            raise OSError(
                errno.EIO,
                "Copy verification failed because the source changed or the "
                "copied contents differ",
                destination,
            )

        try:
            shutil.copystat(source, temp_path, follow_symlinks=False)
        except OSError as error:
            # Metadata is nice to preserve but not worth failing the move.
            logger.debug(f"Could not copy metadata for '{source}': {error}")

        return temp_path
    except BaseException:
        _remove_if_present(temp_path)
        raise


def _move_across_volumes(source: str, destination: str) -> None:
    _ensure_absent(destination)
    temp_path = _copy_to_temp(source, destination)
    destination_created = False
    try:
        _link_or_rename_exclusive(temp_path, destination)
        destination_created = True
    finally:
        _remove_if_present(temp_path)

    try:
        remove_file(source)
    except OSError:
        # The source could not be removed. Leaving both copies is exactly the
        # duplicate-copy bug this module exists to prevent, so remove the new
        # copy (the source is still intact) and report the failure.
        if destination_created:
            try:
                remove_file(destination)
            except OSError as cleanup_error:
                logger.error(
                    f"Could not remove duplicate destination '{destination}' "
                    f"after source deletion failed: {cleanup_error}"
                )
        raise


def move_no_overwrite(source: str | os.PathLike, destination: str | os.PathLike) -> None:
    """Move ``source`` to ``destination``, failing if the destination exists."""
    source_path = _checked_path(source)
    destination_path = _checked_path(destination)
    _ensure_absent(destination_path)

    if _same_volume(source_path, destination_path):
        try:
            _link_or_rename_exclusive(source_path, destination_path)
            return
        except OSError as error:
            if error.errno not in {
                errno.EXDEV,
                errno.EPERM,
                errno.EMLINK,
                errno.ENOTSUP,
                errno.EOPNOTSUPP,
            }:
                raise
            logger.debug(
                f"Falling back to copy for '{source_path}' -> "
                f"'{destination_path}': {error}"
            )

    _move_across_volumes(source_path, destination_path)
