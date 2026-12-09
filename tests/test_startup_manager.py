import fileorganizer.startup_manager as startup_manager


def test_launch_target_uses_executable_when_frozen(monkeypatch):
    monkeypatch.setattr(startup_manager.sys, "frozen", True, raising=False)
    monkeypatch.setattr(startup_manager.sys, "executable", r"C:\Apps\FileOrganizerStealth.exe")

    assert (
        startup_manager.launch_target(r"C:\src\main.py")
        == r"C:\Apps\FileOrganizerStealth.exe"
    )


def test_launch_target_uses_script_when_not_frozen(monkeypatch):
    monkeypatch.delattr(startup_manager.sys, "frozen", raising=False)

    assert startup_manager.launch_target(r"C:\src\main.py") == r"C:\src\main.py"


def test_launch_command_quotes_packaged_exe():
    assert (
        startup_manager._launch_command(r"C:\Program Files\FileOrganizerStealth.exe")
        == '"C:\\Program Files\\FileOrganizerStealth.exe"'
    )


def test_launch_command_prefers_pythonw(tmp_path, monkeypatch):
    python_exe = tmp_path / "python.exe"
    pythonw_exe = tmp_path / "pythonw.exe"
    python_exe.write_text("", encoding="utf-8")
    pythonw_exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(startup_manager.sys, "executable", str(python_exe))

    command = startup_manager._launch_command(r"C:\src\main.py")

    assert command == f'"{pythonw_exe}" "C:\\src\\main.py"'
