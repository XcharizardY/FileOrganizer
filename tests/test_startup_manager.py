import fileorganizer.startup_manager as startup_manager


def test_launch_target_uses_executable_when_frozen(monkeypatch):
    monkeypatch.setattr(startup_manager.sys, "frozen", True, raising=False)
    monkeypatch.setattr(startup_manager.sys, "executable", r"C:\Apps\FileOrganizer.exe")

    assert (
        startup_manager.launch_target(r"C:\src\main.py")
        == r"C:\Apps\FileOrganizer.exe"
    )


def test_launch_target_uses_script_when_not_frozen(monkeypatch):
    monkeypatch.delattr(startup_manager.sys, "frozen", raising=False)

    assert startup_manager.launch_target(r"C:\src\main.py") == r"C:\src\main.py"


def test_launch_command_quotes_packaged_exe():
    assert (
        startup_manager._launch_command(r"C:\Program Files\FileOrganizer.exe")
        == '"C:\\Program Files\\FileOrganizer.exe"'
    )


def test_launch_command_prefers_pythonw(tmp_path, monkeypatch):
    python_exe = tmp_path / "python.exe"
    pythonw_exe = tmp_path / "pythonw.exe"
    python_exe.write_text("", encoding="utf-8")
    pythonw_exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(startup_manager.sys, "executable", str(python_exe))

    command = startup_manager._launch_command(r"C:\src\main.py")

    assert command == f'"{pythonw_exe}" "C:\\src\\main.py"'


def test_migrate_legacy_startup_rewrites_the_existing_entry(monkeypatch):
    writes = []
    deletes = []
    monkeypatch.setattr(startup_manager, "_WINREG_AVAILABLE", True)
    monkeypatch.setattr(
        startup_manager, "legacy_startup_command", lambda: '"C:\\old.exe"'
    )
    monkeypatch.setattr(
        startup_manager, "_launch_command", lambda target: '"C:\\new.exe"'
    )
    monkeypatch.setattr(
        startup_manager,
        "_write_value",
        lambda name, command: writes.append((name, command)) or True,
    )
    monkeypatch.setattr(
        startup_manager,
        "_delete_value",
        lambda name: deletes.append(name) or True,
    )

    assert startup_manager.migrate_legacy_startup(r"C:\new.exe") is True

    assert writes == [("FileOrganizer", '"C:\\new.exe"')]
    assert deletes == ["FileOrganizerStealth"]


def test_migrate_legacy_startup_keeps_the_old_entry_on_write_failure(
    monkeypatch,
):
    deletes = []
    monkeypatch.setattr(startup_manager, "_WINREG_AVAILABLE", True)
    monkeypatch.setattr(
        startup_manager, "legacy_startup_command", lambda: '"C:\\old.exe"'
    )
    monkeypatch.setattr(
        startup_manager, "_launch_command", lambda target: '"C:\\new.exe"'
    )
    monkeypatch.setattr(startup_manager, "_write_value", lambda name, command: False)
    monkeypatch.setattr(
        startup_manager,
        "_delete_value",
        lambda name: deletes.append(name) or True,
    )

    assert startup_manager.migrate_legacy_startup(r"C:\new.exe") is False
    assert deletes == []


def test_disable_startup_removes_new_and_legacy_values(monkeypatch):
    deletes = []
    monkeypatch.setattr(startup_manager, "_WINREG_AVAILABLE", True)
    monkeypatch.setattr(
        startup_manager,
        "_delete_value",
        lambda name: deletes.append(name) or True,
    )

    assert startup_manager.disable_startup() is True
    assert deletes == ["FileOrganizer", "FileOrganizerStealth"]
