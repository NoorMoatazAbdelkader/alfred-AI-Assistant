"""Settings and private data, kept in ~/.alfred (which the assistant's own file actions cannot reach)."""
import copy
import json
import os
from pathlib import Path

DATA = Path.home() / ".alfred"
FILE = DATA / "settings.json"
DEFAULTS = {
    "model": "qwen3.5:9b",
    "speak": True,
    "listen": True,  # keep the microphone open and wait for the name
    "server": "",  # user@address
    "server_port": 22,
    "phone_enabled": False,
    "phones": [],  # [{"name": ..., "token_hash": ...}]
    "daily": {},  # what the user changed; the rest is in daily.DEFAULTS
    "used": {},  # how often each movement of the window was seen
}


def load():
    try:
        saved = json.loads(FILE.read_text("utf-8"))
    except FileNotFoundError:
        saved = {}
    return copy.deepcopy(DEFAULTS) | saved


def save(settings):
    DATA.mkdir(exist_ok=True)
    temp = FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(settings, indent=2), "utf-8")
    os.replace(temp, FILE)
