from history import MoveHistory


def _make_history(tmp_path, max_rows=1000):
    return MoveHistory(str(tmp_path / "history.db"), max_rows=max_rows)


def test_record_move_and_recent_order(tmp_path):
    history = _make_history(tmp_path)

    first = history.record_move("C:/Downloads/a.pdf", "C:/Docs/a.pdf", "Documents", ".pdf")
    second = history.record_move("C:/Downloads/b.pdf", "C:/Docs/b.pdf", "Documents", ".pdf")

    records = history.recent()

    assert [record["id"] for record in records] == [second, first]
    assert records[0]["file_name"] == "b.pdf"
    assert records[0]["status"] == "MOVED"
    assert records[0]["base_category"] == "Documents"
    assert records[0]["file_type"] == ".pdf"


def test_undo_restores_file_to_original_folder(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    destination.write_text("demo", encoding="utf-8")
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")

    success, message = history.undo(record_id)

    assert success is True
    assert "Restored" in message
    assert source.read_text(encoding="utf-8") == "demo"
    assert not destination.exists()
    assert history.recent()[0]["status"] == "UNDONE"


def test_undo_refuses_when_destination_is_missing(tmp_path):
    history = _make_history(tmp_path)
    source = tmp_path / "Downloads" / "report.pdf"
    source.parent.mkdir()
    destination = tmp_path / "Docs" / "report.pdf"
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")

    success, message = history.undo(record_id)

    assert success is False
    assert "no longer exists" in message
    assert history.recent()[0]["status"] == "MISSING"


def test_undo_refuses_when_original_path_is_occupied(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    source.write_text("new", encoding="utf-8")
    destination = docs / "report.pdf"
    destination.write_text("old", encoding="utf-8")
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")

    success, message = history.undo(record_id)

    assert success is False
    assert "already exists" in message
    assert destination.is_file()


def test_undo_refuses_when_original_folder_is_missing(tmp_path):
    history = _make_history(tmp_path)
    source = tmp_path / "Gone" / "report.pdf"
    docs = tmp_path / "Docs"
    docs.mkdir()
    destination = docs / "report.pdf"
    destination.write_text("demo", encoding="utf-8")
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")

    success, message = history.undo(record_id)

    assert success is False
    assert "folder no longer exists" in message
    assert destination.is_file()


def test_undo_twice_is_refused(tmp_path):
    history = _make_history(tmp_path)
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    destination.write_text("demo", encoding="utf-8")
    record_id = history.record_move(str(source), str(destination), "Documents", ".pdf")

    assert history.undo(record_id)[0] is True
    success, message = history.undo(record_id)

    assert success is False
    assert "already been undone" in message


def test_history_is_pruned_to_max_rows(tmp_path):
    history = _make_history(tmp_path, max_rows=2)

    ids = [
        history.record_move(f"C:/Downloads/{name}.pdf", f"C:/Docs/{name}.pdf")
        for name in ("a", "b", "c")
    ]

    records = history.recent()

    assert len(records) == 2
    assert {record["id"] for record in records} == set(ids[1:])


def test_unknown_undo_record_is_refused(tmp_path):
    history = _make_history(tmp_path)

    success, message = history.undo(9999)

    assert success is False
    assert "not found" in message
