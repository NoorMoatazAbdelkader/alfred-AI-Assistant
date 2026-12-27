"""Uses Windows' real ssh and sftp against a small SSH server that runs only during the test."""
import asyncio
import threading

import asyncssh
import pytest

from alfred import actions, remote


@pytest.fixture
def server(tmp_path, monkeypatch):
    root = tmp_path / "server"
    root.mkdir()
    host_key, user_key = (asyncssh.generate_private_key("ssh-ed25519") for _ in range(2))
    user_key.write_private_key(str(tmp_path / "id"))
    commands = []

    def run(process):
        commands.append(process.command)
        process.stdout.write("up 3 days\n")
        process.exit(0 if process.command == "uptime" else 7)

    async def start():
        return await asyncssh.listen(
            "127.0.0.1", 0, server_host_keys=[host_key], process_factory=run,
            authorized_client_keys=asyncssh.import_authorized_keys(user_key.export_public_key().decode()),
            sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=str(root).encode()))

    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    listening = asyncio.run_coroutine_threadsafe(start(), loop).result(10)
    port = listening.get_port()
    known = tmp_path / "known_hosts"
    known.write_text(f"[127.0.0.1]:{port} {host_key.export_public_key().decode()}")
    monkeypatch.setattr(remote, "OPTIONS", [
        *remote.OPTIONS, "-F", "none", "-i", str(tmp_path / "id"), "-o", f"UserKnownHostsFile={known.as_posix()}"])
    yield {"server": "tester@127.0.0.1", "server_port": port}, root, commands, known
    loop.call_soon_threadsafe(listening.close)
    loop.call_soon_threadsafe(loop.stop)


def test_commands_need_approval_and_run_exactly_as_shown(server, do, user):
    settings, _, commands, _ = server
    do.context.settings = settings
    with pytest.raises(actions.Refused, match="did not approve"):
        do("run_on_server", command="uptime")
    assert commands == [] and "uptime" in user.asked[0]
    user.answer = True
    assert do("run_on_server", command="uptime") == "exit code 0\nup 3 days"
    assert do("run_on_server", command="echo 'a b' | wc").startswith("exit code 7")
    assert commands == ["uptime", "echo 'a b' | wc"]


def test_send_files_and_folders_without_overwriting(server, do, user, home):
    settings, root, _, _ = server
    do.context.settings = settings
    folder = home / "Documents" / "trip [1] photos"
    folder.mkdir()
    (folder / "a.txt").write_text("one")
    (folder / "صورة.txt").write_text("three")
    (home / "Documents" / "b c.txt").write_text("two")
    with pytest.raises(actions.Refused, match="did not approve"):
        do("send_to_server", path="Documents\\b c.txt")
    assert not list(root.iterdir())
    user.answer = True
    do("send_to_server", path="Documents\\b c.txt")
    do("send_to_server", path="Documents\\b c.txt")
    do("send_to_server", path="Documents\\trip [1] photos")
    assert [f.read_text() for f in root.rglob("b c.txt")] == ["two", "two"]
    assert [f.read_text() for f in root.rglob("a.txt")] == ["one"]
    assert [f.read_text() for f in root.rglob("صورة.txt")] == ["three"]


def test_an_unknown_server_key_is_refused(server):
    settings, _, commands, known = server
    known.write_text("")
    with pytest.raises(remote.RemoteError, match="failed"):
        remote.run_command(settings, "uptime")
    assert commands == []


@pytest.mark.parametrize("address", ["", "-oProxyCommand=calc", "me@-oProxyCommand=calc", "me@a b", "me@host;x"])
def test_bad_addresses_are_refused(address):
    with pytest.raises(remote.RemoteError):
        remote.run_command({"server": address, "server_port": 22}, "uptime")
