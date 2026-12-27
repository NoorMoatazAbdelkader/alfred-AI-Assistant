from types import SimpleNamespace

import pytest

from alfred import actions, windows


class User:
    """Stands in for the person: records what was asked and gives the set answer."""

    def __init__(self):
        self.answer, self.asked = False, []

    def confirm(self, text):
        self.asked.append(text)
        return self.answer


@pytest.fixture
def user():
    return User()


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = (tmp_path / "home").resolve()
    for name in ("Documents", "Downloads", "AppData", ".ssh"):
        (home / name).mkdir(parents=True)
    monkeypatch.setattr(actions, "HOME", home)
    return home


@pytest.fixture
def binned(monkeypatch, tmp_path):
    """Moves things to a fake bin, so tests do not fill the real Recycle Bin."""
    gone = []

    def recycle(path):
        path.rename(tmp_path / f"bin{len(gone)}")
        gone.append(path)

    monkeypatch.setattr(windows, "recycle", recycle)
    return gone


@pytest.fixture
def do(user, home):
    offered = []
    phone = SimpleNamespace(check=lambda: None, offer=offered.append)
    context = actions.Context({"server": "", "server_port": 22}, user.confirm, phone)

    def do(name, /, **args):
        return actions.run(context, name, args)

    do.context, do.offered = context, offered
    return do
