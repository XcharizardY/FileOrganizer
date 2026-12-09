"""File-category names and extension mapping helpers.

The sorter ships with a broad built-in extension table, but users can add or
re-map extensions in Settings. Keeping the parsing and validation here means
the settings UI, config loader, and sorter all agree on the same rules.
"""

from __future__ import annotations

CATEGORY_NAMES = (
    "Images",
    "Documents",
    "Spreadsheets",
    "Presentations",
    "Code",
    "Archives",
    "Videos",
    "Audio",
    "Executables",
    "Fonts",
    "Others",
)
CATEGORY_SET = frozenset(CATEGORY_NAMES)
CATEGORIES_LIST = list(CATEGORY_NAMES)
OTHER_CATEGORY = "Others"


def normalize_extension(value: str) -> str:
    """Return a lowercase extension with one leading dot.

    ``psd``, ``.PSD`` and ``*.psd`` all become ``.psd``. An empty or invalid
    value returns an empty string.
    """
    token = str(value or "").strip().lower()
    token = token.lstrip("*")
    if not token:
        return ""
    if not token.startswith("."):
        token = f".{token}"
    suffix = token[1:]
    if not suffix or any(
        not (character.isalnum() or character in "._+-")
        for character in suffix
    ):
        return ""
    return token


def parse_extension_map(text: str) -> tuple[dict[str, str], list[str]]:
    """Parse ``extension = Category`` lines from the settings editor.

    Blank lines and lines beginning with ``#`` are ignored. Invalid lines are
    returned as human-readable errors so the dialog can refuse to save rather
    than silently dropping a user's rule.
    """
    mapping: dict[str, str] = {}
    errors: list[str] = []

    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        separator = "=" if "=" in line else ":" if ":" in line else ""
        if not separator:
            errors.append(
                f"Line {line_number}: expected 'extension = Category'"
            )
            continue

        extension_text, category_text = line.split(separator, 1)
        extension = normalize_extension(extension_text)
        category = category_text.strip()

        if not extension:
            errors.append(
                f"Line {line_number}: '{extension_text.strip()}' is not a "
                "valid extension"
            )
            continue
        if category not in CATEGORY_SET:
            errors.append(
                f"Line {line_number}: '{category}' is not a category. Use "
                f"one of: {', '.join(CATEGORY_NAMES)}"
            )
            continue

        mapping[extension] = category

    return mapping, errors
