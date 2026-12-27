import numpy as np
import pytest

from alfred.voice import BACKUP_TONE, CLOSE_WORDS, Speaker, clearer, command_after_name, speech_parts


@pytest.mark.parametrize("heard,command", [
    ("Alfred, open Spotify.", "open Spotify."), ("Hey Alfred. What time is it?", "What time is it?"),
    ("Alfred.", ""), ("alfred stop", "stop"), ("Okay, Alfred", ""), ("Alford Open Spotify", "Open Spotify"), (" ALFREDO", ""), ("Elfred, close.", "close."),
    ("I watched a film about Alfred.", None), ("Alfredo sauce is great.", None), ("Wilfred, come here", None), ("Albert, come here", None), ("All friends are welcome", None), ("", None)])
def test_name(heard, command):
    assert command_after_name(heard) == command


@pytest.mark.parametrize("heard,closes", [
    ("Close.", True), ("Closing", True), ("Closes.", True), ("I'm done.", True), ("I am done", True), ("Okay, I'm done, thanks.", True), ("Close, Alfred.", True),
    ("Close the calculator.", False), ("I'm done with the report, zip it.", False), ("Closed", False), ("", False)])
def test_closing_words(heard, closes):
    assert bool(CLOSE_WORDS.fullmatch(heard)) == closes


def test_speech_is_joined_into_flowing_parts():
    text = "Done. Your invoices folder is zipped and sits in Documents. " + "It is next to the original. " * 12 + "Bye!"
    parts = speech_parts(text)
    assert " ".join(parts).split() == text.split()
    assert parts[0].startswith("Done. Your") and len(parts[0]) < 80 and len(parts) <= 4
    assert speech_parts(" ... ") == []
    long = "The sky looks blue because of the air, which scatters blue light far more than it scatters red light."
    assert speech_parts(long) == ["The sky looks blue because of the air,", long.split(", ")[1]]


def test_clearer_voice_keeps_its_length_and_gains_highs():
    noise = np.random.default_rng(0).normal(0, 0.1, 24000)
    y = clearer(noise, 24000, BACKUP_TONE)
    power = np.abs(np.fft.rfft(y)) ** 2  # one bin is one Hz
    assert len(y) == 48000 and np.isfinite(y).all()
    assert power[10000:13000].mean() > 1e-3 * power[5000:9000].mean()
    assert power[600:1500].mean() > 5 * power[60:120].mean()


def test_backup_voice_takes_over(monkeypatch):
    def fails(*_):
        raise RuntimeError("CUDA out of memory")
    tone = np.sin(np.arange(24000) / 20)
    monkeypatch.setattr(Speaker, "_load_backup", lambda self: lambda text: (tone, 24000, BACKUP_TONE))
    monkeypatch.setattr(Speaker, "_load_voice", fails)  # no room when Alfred starts
    assert len(Speaker(None).sound("Hello.")) > 40000
    monkeypatch.setattr(Speaker, "_load_voice", lambda self: fails)  # no room later on
    speaker = Speaker(None)
    assert len(speaker.sound("Hello.")) > 40000 and speaker._voice is not fails
