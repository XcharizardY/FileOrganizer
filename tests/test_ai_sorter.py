import datetime
import os
import time
from pathlib import Path

import ai_sorter
from ai_sorter import get_unique_path, resolve_metadata, sort_folder


def _age_file(path: Path, seconds: int = 3600) -> None:
    """Backdate a file so is_file_stable() doesn't wait a full second."""
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp))


def test_sort_folder_routes_categories_and_ignores_junk(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    images = tmp_path / "Images"

    for name in ["report.pdf", "photo.png", "archive.zip", "unknown.xyz", "partial.pdf.part", "README"]:
        path = downloads / name
        path.write_text("demo", encoding="utf-8")
        _age_file(path)
    (downloads / "existing-folder").mkdir()

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs), "Images": str(images)},
        sort_by_extension=False,
    )

    assert {action["filename"] for action in actions} == {
        "report.pdf", "photo.png", "archive.zip", "unknown.xyz"
    }
    assert (docs / "report.pdf").is_file()
    assert (images / "photo.png").is_file()
    assert (downloads / "Archives" / "archive.zip").is_file()
    assert (downloads / "Others" / "unknown.xyz").is_file()
    assert (downloads / "partial.pdf.part").is_file()
    assert (downloads / "README").is_file()
    assert (downloads / "existing-folder").is_dir()


def test_sort_by_extension_uses_chronological_folder_and_unique_name(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    source = downloads / "report.pdf"
    source.write_text("new", encoding="utf-8")
    stamp = datetime.datetime(2024, 3, 15, 12, 0).timestamp()
    os.utime(source, (stamp, stamp))

    target_dir = docs / "PDF" / "2024" / "March"
    target_dir.mkdir(parents=True)
    (target_dir / "report.pdf").write_text("old", encoding="utf-8")

    actions = sort_folder(
        downloads,
        use_chronological=True,
        routing_map={"Documents": str(docs)},
        sort_by_extension=True,
    )

    assert len(actions) == 1
    assert Path(actions[0]["dest_path"]) == target_dir / "report (1).pdf"
    assert (target_dir / "report (1).pdf").read_text(encoding="utf-8") == "new"
    assert (target_dir / "report.pdf").read_text(encoding="utf-8") == "old"


def test_move_failure_does_not_abort_other_files(tmp_path, monkeypatch):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    docs = tmp_path / "Docs"
    for name in ["bad.pdf", "good.pdf"]:
        path = downloads / name
        path.write_text("demo", encoding="utf-8")
        _age_file(path)

    real_move = ai_sorter.shutil.move

    def flaky_move(source, destination):
        if Path(source).name == "bad.pdf":
            raise OSError("file is locked")
        return real_move(source, destination)

    monkeypatch.setattr(ai_sorter.shutil, "move", flaky_move)

    actions = sort_folder(
        downloads,
        use_chronological=False,
        routing_map={"Documents": str(docs)},
        sort_by_extension=False,
    )

    assert [action["filename"] for action in actions] == ["good.pdf"]
    assert (downloads / "bad.pdf").is_file()
    assert (docs / "good.pdf").is_file()


def test_resolve_metadata_matches_whole_words_and_document_type():
    projects = [
        {"project_id": 1, "project_name": "Acme", "client_id": 2, "client_name": "Bob"},
        {"project_id": 2, "project_name": "App", "client_id": 3, "client_name": "Carol"},
    ]

    assert resolve_metadata("Acme invoice 2024.pdf", projects) == ("INVOICE", 1, 2, "Acme")
    assert resolve_metadata("Bob contract.pdf", projects) == ("CONTRACT", 1, 2, "Acme")
    assert resolve_metadata("Apple logo.png", projects) == ("ASSET", None, None, None)
    assert resolve_metadata("random design.txt", projects) == ("ASSET", None, None, None)


def test_get_unique_path_increments_counter(tmp_path):
    source = tmp_path / "photo.jpg"
    source.write_text("source", encoding="utf-8")
    target_dir = tmp_path / "out"
    target_dir.mkdir()
    (target_dir / "photo.jpg").write_text("1", encoding="utf-8")
    (target_dir / "photo (1).jpg").write_text("2", encoding="utf-8")

    assert get_unique_path(target_dir, source) == target_dir / "photo (2).jpg"
