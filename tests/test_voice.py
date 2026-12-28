import time
from threading import Event, Thread
from types import SimpleNamespace

import numpy as np
import pytest

from alfred.voice import BACKUP_TONE, CLOSE_WORDS, Listener, Speaker, clearer, command_after_name, heard, pronounced, speech_parts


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


def test_stop_ends_listening_and_the_next_talk_still_works(monkeypatch):
    class QuietMicrophone:
        def __init__(self, blocksize, callback, **_):
            self.on, self.send = True, lambda: callback(np.zeros((blocksize, 1), "float32"))

        def __enter__(self):
            def run():
                while self.on:
                    self.send()
                    time.sleep(0.005)
            Thread(target=run, daemon=True).start()

        def __exit__(self, *_):
            self.on = False

    monkeypatch.setattr("alfred.voice.sounddevice.InputStream", QuietMicrophone)
    monkeypatch.setattr(Listener, "load", lambda self: None)
    states = []

    def wait_for(state):
        end = time.monotonic() + 3
        while state not in states and time.monotonic() < end:
            time.sleep(0.01)
        assert state in states
        states.clear()

    listener = Listener(SimpleNamespace(speaking=Event()), print, states.append, print, print, print)
    listener.cancel()  # nothing to stop yet, and it must not spoil the next talk
    for _ in range(2):
        listener.talk_now()
        wait_for("listening")
        listener.cancel()
        wait_for("off")


def test_prayer_names_are_spelled_for_the_voice():
    assert pronounced("Asr in 10 minutes, then Maghrib.") == "Ahser in 10 minutes, then Maghrib."
    assert pronounced("Fajr and Dhuhr") == "Fudger and Zuhr" and pronounced("Basra") == "Basra"


def test_misheard_prayer_names():
    assert heard("I prayed fodger.") == "I prayed Fajr." and heard("I just prayed door") == "I just prayed Dhuhr"
    assert heard("When is Asser, and Magreeb and Zor?") == "When is Asr, and Maghrib and Dhuhr?"
    for text in ("Close the door for dinner", "Open the folder on my desktop", "A finger or a burger", "Send the answer to her"):
        assert heard(text) == text


def test_the_voice_leaves_the_graphics_card_and_comes_back(monkeypatch):
    def voice(name):
        return lambda text: (used.append(name), (np.sin(np.arange(24000) / 20).astype("float32"), 24000, BACKUP_TONE))[1]

    def move(device):
        moves.append(device)
        if device == "cuda" and full:
            raise RuntimeError("no room")
    used, moves, full = [], [], False
    monkeypatch.setattr(Speaker, "_load_backup", lambda self: voice("backup"))
    speaker = Speaker(None)
    speaker._voice = speaker._own = voice("own")
    speaker._move = move
    speaker.sound("Hello.")
    speaker.sleep()
    assert speaker.asleep and moves == ["cpu"]
    speaker.sound("Drink water.")
    assert not speaker.asleep and moves == ["cpu", "cuda"] and used == ["own", "own"]
    full = True
    speaker.sleep()
    speaker.sound("Hello.")
    speaker.sound("Hello.")
    assert used[2:] == ["backup", "backup"] and moves[2:] == ["cpu", "cuda"]  # tried once, not for every sentence
    full = False
    speaker.sleep()
    speaker.sound("Hello.")
    assert used[-1] == "own"
