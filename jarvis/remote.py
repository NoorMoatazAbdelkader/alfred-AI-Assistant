"""The home server, through Windows' own OpenSSH client with key sign-in."""
import re
import subprocess
from datetime import datetime

TARGET = re.compile(r"[A-Za-z0-9_][\w.-]*@[A-Za-z0-9][A-Za-z0-9.-]*", re.ASCII)
OPTIONS = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
           "-o", "ClearAllForwardings=yes"]
INBOX = "jarvis-inbox"


class RemoteError(Exception):
    pass


def check(settings):
    if not settings["server"]:
        raise RemoteError("No home server is set up yet. Add it in Settings.")
    if not TARGET.fullmatch(settings["server"]):
        raise RemoteError("The server address in Settings must look like name@192.168.1.20.")
    return settings["server"], str(int(settings["server_port"]))


def _call(args, timeout, stdin=""):
    try:
        done = subprocess.run(args, input=stdin, capture_output=True, encoding="utf-8", errors="replace",
                              timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise RemoteError(f"No answer after {timeout} seconds. A command may still be running on the server.")
    if done.returncode == 255 or (done.returncode and args[0] != "ssh"):
        raise RemoteError(f"The server connection failed: {done.stderr.strip()[-500:]}")
    return done


def run_command(settings, command):
    target, port = check(settings)
    done = _call(["ssh", *OPTIONS, "-p", port, target, command], 120)
    return f"exit code {done.returncode}\n{(done.stdout + done.stderr).strip()[-6000:]}"


def send(settings, path):
    target, port = check(settings)
    # A new folder per send, so nothing on the server is ever overwritten.
    folder = f"{INBOX}/{datetime.now():%Y%m%d-%H%M%S-%f}"
    # Windows names cannot contain quotes or line breaks, so the quoted path is safe in this script.
    script = f'-mkdir {INBOX}\nmkdir {folder}\nput -r "{path.as_posix()}" {folder}/\n'
    _call(["sftp", *OPTIONS, "-P", port, "-b", "-", target], 3600, script)
    return f"{folder}/{path.name}"
