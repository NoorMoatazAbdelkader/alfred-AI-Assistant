import subprocess
import zipfile

import pytest

from alfred import actions, windows
from alfred.actions import Refused, safe_path


# --- what the model may ask for ---

@pytest.mark.parametrize("name,args", [
    ("run_powershell", {"command": "dir"}),
    ("find_files", {}),
    ("find_files", {"words": "a", "shell": "dir"}),
    ("find_files", {"words": ["a"]}),
    ("find_files", {"words": "a\nb"}),
    ("find_files", {"words": "a" * 3000}),
    ("find_files", "words"),
    ("media", {"key": "format_disk"}),
])
def test_unknown_actions_and_bad_inputs_are_refused(do, name, args):
    with pytest.raises(Refused):
        actions.run(do.context, name, args)


# --- paths ---

@pytest.mark.parametrize("path", [
    "", "C:\\Windows\\System32\\drivers\\etc\\hosts", "..\\other", "Documents\\..\\..\\x", "\\Windows", "C:Windows",
    "\\\\server\\share\\x", "//server/share/x", "\\\\?\\C:\\Windows", "\\\\.\\PhysicalDrive0",
    "AppData", "appdata\\x", ".ssh\\id_rsa", "Documents\\project\\.env", "NTUSER.DAT",
    "Documents\\WindowsPowerShell\\profile.ps1", "Documents\\a.txt:hidden", "Documents\\CON", "Documents\\a.txt.",
    "Documents\\a\0b", "~root\\x",
])
def test_dangerous_paths_are_refused(home, path):
    with pytest.raises(Refused):
        safe_path(path, exists=False)


def test_normal_paths_work(home):
    assert safe_path("Documents") == home / "Documents"
    assert safe_path(f'"{home}\\Documents\\new file.txt"', exists=False) == home / "Documents" / "new file.txt"
    with pytest.raises(Refused, match="does not exist"):
        safe_path("Documents\\missing.txt")


def test_a_junction_out_of_the_user_folder_is_refused(home, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("x")
    link = home / "Documents" / "link"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)
    with pytest.raises(Refused):
        safe_path("Documents\\link\\secret.txt")


def test_the_app_cannot_change_itself():
    with pytest.raises(Refused):
        safe_path(str(actions.PROJECT / "alfred" / "actions.py"))
    with pytest.raises(Refused):
        actions._changeable(actions.PROJECT.parent)


# --- zip and unzip ---

def test_zip_then_unzip_gives_the_same_files_and_overwrites_nothing(do, home):
    folder = home / "Documents" / "trip"
    (folder / "sub" / "empty").mkdir(parents=True)
    (folder / "a.txt").write_text("one")
    (folder / "sub" / "صورة.bin").write_bytes(bytes(range(256)) * 1000)
    (home / "Documents" / "trip.zip").write_text("already here")

    do("compress", path="Documents\\trip")
    assert (home / "Documents" / "trip.zip").read_text() == "already here"
    do("extract", path="Documents\\trip (2).zip")

    out = home / "Documents" / "trip (2)" / "trip"
    assert (out / "a.txt").read_text() == "one"
    assert (out / "sub" / "صورة.bin").read_bytes() == bytes(range(256)) * 1000
    assert (out / "sub" / "empty").is_dir()
    assert not list(home.rglob("*.part"))


def test_zip_one_file(do, home):
    (home / "Documents" / "a.b.txt").write_text("one")
    do("compress", path="Documents\\a.b.txt")
    with zipfile.ZipFile(home / "Documents" / "a.b.zip") as z:
        assert z.namelist() == ["a.b.txt"]


@pytest.mark.parametrize("entry", [
    "../evil.txt", "a/../../evil.txt", "C:/evil.txt", "/evil.txt", "//server/share/evil", "a.txt:x", "CON"])
def test_unsafe_zips_are_refused_whole(do, home, entry):
    with zipfile.ZipFile(home / "Downloads" / "bad.zip", "w") as z:
        z.writestr("good.txt", "x")
        z.writestr(entry, "x")
    before = set(home.rglob("*"))
    with pytest.raises(Refused, match="unsafe"):
        do("extract", path="Downloads\\bad.zip")
    assert set(home.rglob("*")) == before


def test_zip_bombs_and_broken_zips_are_refused(do, home, monkeypatch):
    with zipfile.ZipFile(home / "Downloads" / "big.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("zeros", b"\0" * 5_000_000)
    with monkeypatch.context() as m:
        m.setattr(actions, "MAX_UNZIPPED", 1_000_000)
        with pytest.raises(Refused, match="too much"):
            do("extract", path="Downloads\\big.zip")

    bad = home / "Downloads" / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("a.txt", "hello world")
    bad.write_bytes(bad.read_bytes().replace(b"hello world", b"HELLO world", 1))
    with pytest.raises(Refused):
        do("extract", path="Downloads\\bad.zip")
    assert not (home / "Downloads" / "bad").exists()


# --- approval ---

def test_delete_needs_approval(do, home, user, binned):
    file = home / "Downloads" / "old.txt"
    file.write_text("x")
    with pytest.raises(Refused, match="did not approve"):
        do("delete_file", path="Downloads\\old.txt")
    assert file.exists() and str(file) in user.asked[0]
    user.answer = True
    do("delete_file", path="Downloads\\old.txt")
    assert binned == [file]


@pytest.mark.parametrize("path", ["~", "Documents", "Downloads"])
def test_main_folders_are_never_deleted_or_moved(do, home, user, binned, path):
    user.answer = True
    with pytest.raises(Refused):
        do("delete_file", path=path)
    with pytest.raises(Refused):
        do("move_file", source=path, destination="Documents\\x")
    assert not binned


def test_move_rename_and_replace(do, home, user, binned):
    docs = home / "Documents"
    (docs / "a.txt").write_text("new")
    do("move_file", source="Documents\\a.txt", destination="Documents\\work\\b.txt")
    assert (docs / "work" / "b.txt").read_text() == "new" and not user.asked

    (home / "Downloads" / "b.txt").write_text("old")
    with pytest.raises(Refused, match="did not approve"):
        do("move_file", source="Documents\\work\\b.txt", destination="Downloads")
    assert (home / "Downloads" / "b.txt").read_text() == "old"
    user.answer = True
    do("move_file", source="Documents\\work\\b.txt", destination="Downloads")
    assert (home / "Downloads" / "b.txt").read_text() == "new"
    assert binned == [home / "Downloads" / "b.txt"]


def test_move_refuses_to_swallow_itself(do, home, user, binned):
    (home / "Documents" / "a" / "a").mkdir(parents=True)
    user.answer = True
    with pytest.raises(Refused):
        do("move_file", source="Documents\\a", destination="Documents\\a\\b\\c")
    with pytest.raises(Refused):
        do("move_file", source="Documents\\a\\a", destination="Documents")
    assert not binned


def test_sending_to_the_phone_needs_approval(do, home, user):
    (home / "Documents" / "a.txt").write_text("x")
    with pytest.raises(Refused):
        do("send_to_phone", path="Documents\\a.txt")
    assert do.offered == []
    user.answer = True
    do("send_to_phone", path="Documents\\a.txt")
    assert do.offered == [home / "Documents" / "a.txt"]


# --- reading and opening ---

def test_programs_are_not_opened_as_files(do, home, monkeypatch):
    opened = []
    monkeypatch.setattr(actions.os, "startfile", opened.append)
    for name in ("a.exe", "a.bat", "a.ps1", "a.lnk", "a.url", "a.html", "a.py", "a.txt.scr", "a"):
        (home / "Downloads" / name).write_text("x")
        with pytest.raises(Refused):
            do("open_file", path=f"Downloads\\{name}")
    (home / "Downloads" / "a.txt").write_text("x")
    do("open_file", path="Downloads\\a.txt")
    assert opened == [home / "Downloads" / "a.txt"]


@pytest.mark.parametrize("address", ["file:///C:/x", "youtube.com/?q=secret", "javascript:x", "a b.com", "localhost"])
def test_only_plain_site_names_open(do, user, monkeypatch, address):
    monkeypatch.setattr(actions.os, "startfile", lambda target: pytest.fail(f"opened {target}"))
    user.answer = True
    with pytest.raises(Refused):
        do("open_website", address=address)


def test_find_skips_private_folders(do, home):
    (home / "Documents" / "Budget 2026.xlsx").write_text("x")
    (home / "AppData" / "budget.txt").write_text("x")
    (home / ".ssh" / "budget").write_text("x")
    assert do("find_files", words="budget") == str(home / "Documents" / "Budget 2026.xlsx")
    assert do("find_files", words="nothing-like-this") == "Nothing found."


def test_ambiguous_close_is_refused(do, monkeypatch):
    monkeypatch.setattr(windows, "list_windows", lambda: [(1, "a - Notepad", "notepad"), (2, "b - Notepad", "notepad")])
    with pytest.raises(Refused, match="Several"):
        do("control_window", window="notepad", what="close")
