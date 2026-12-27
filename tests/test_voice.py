import pytest

from jarvis.voice import CLOSE_WORDS, command_after_name


@pytest.mark.parametrize("heard,command", [
    ("Jarvis, open Spotify.", "open Spotify."), ("Hey Jarvis. What time is it?", "What time is it?"),
    ("Jarvis.", ""), ("jarvis stop", "stop"), ("Okay, Jarvis", ""), ("Javis Open Spotify", "Open Spotify"), (" JAVAS", ""), ("Java's close.", "close."),
    ("Java is a language", None), ("Jars of jam", None),
    ("I watched a film about Jarvis.", None), ("Travis, come here", None), ("", None)])
def test_name(heard, command):
    assert command_after_name(heard) == command


@pytest.mark.parametrize("heard,closes", [
    ("Close.", True), ("Closing", True), ("I'm done.", True), ("I am done", True), ("Okay, I'm done, thanks.", True), ("Close, Jarvis.", True),
    ("Close the calculator.", False), ("I'm done with the report, zip it.", False), ("Closed", False), ("", False)])
def test_closing_words(heard, closes):
    assert bool(CLOSE_WORDS.fullmatch(heard)) == closes
