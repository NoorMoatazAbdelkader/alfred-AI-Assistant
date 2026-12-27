import pytest

from jarvis.voice import command_after_name


@pytest.mark.parametrize("heard,command", [
    ("Jarvis, open Spotify.", "open Spotify."), ("Hey Jarvis. What time is it?", "What time is it?"),
    ("Jarvis.", ""), ("jarvis stop", "stop"), ("Okay, Jarvis", ""), ("Javis Open Spotify", "Open Spotify"), (" JAVAS", ""),
    ("Java is a language", None), ("Jars of jam", None),
    ("I watched a film about Jarvis.", None), ("Travis, come here", None), ("", None)])
def test_name(heard, command):
    assert command_after_name(heard) == command
