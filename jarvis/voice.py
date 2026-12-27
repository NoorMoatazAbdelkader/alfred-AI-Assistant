"""Hearing and speaking, all on this PC. Sound is kept in memory only and never saved or sent."""
import hashlib
import logging
import queue
import re
import threading
import time
import urllib.request

import numpy as np
import sounddevice
from faster_whisper import WhisperModel
from faster_whisper.vad import VadOptions, get_speech_timestamps
from kokoro_onnx import Kokoro

from .settings import DATA

RATE = 16000
BLOCK = RATE // 5
SILENCE_SECONDS = 0.8  # a pause this long ends a sentence
MAX_SECONDS = 20
WAIT_SECONDS = 8  # how long to wait for a command after "Yes?" or the talk key
VOICE_FILES = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/"
VOICE_HASHES = {
    "kokoro-v1.0.onnx": "beb0d1848dee9a49da392cc3df26958d46cfa35d321edf434f52949153f0df3a",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"}
VOICE_SPEED = 0.95
# The name as the speech model spells it in different accents: Jarvis, Javis, Jervis, Javas. It must start the sentence.
WAKE = re.compile(r"^\W*(?:(?:hey|hi|hello|ok|okay|yo)\W+)?j[ae]h?r?v[iaeu]'?(?:ss?|ce)\b\W*(.*)$", re.I | re.S)

# Only these exact phrases, so "close the calculator" is still a normal command.
CLOSE_WORDS = re.compile(
    r"\W*(?:ok|okay|thanks|thank you)?\W*(?:close|closing|close (?:it|yourself|the window)|i'?m (?:all )?done|i am (?:all )?done"
    r"|that'?s all|that is all|goodbye|bye)(?:\W+(?:now|jarvis|thanks|thank you))*\W*", re.I)


def command_after_name(text):
    """'Hey Jarvis, open Spotify.' -> 'open Spotify.'; just the name -> ''; no name -> None."""
    match = WAKE.match(text)
    return match[1].strip() if match else None


def _voice_file(name):
    """The path of a voice file, downloaded and checked the first time."""
    path = DATA / "models" / name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".part")
        urllib.request.urlretrieve(VOICE_FILES + name, part)
        with open(part, "rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != VOICE_HASHES[name]:
                part.unlink()
                raise OSError(f"The download of {name} was damaged. Please try again.")
        part.replace(path)
    return path


class Speaker:
    """Reads replies aloud, one at a time."""

    def __init__(self, on_change):
        self.speaking = threading.Event()
        self._on_change = on_change
        self._queue = queue.Queue()
        self._stop = threading.Event()
        self._voice = None
        threading.Thread(target=self._run, daemon=True).start()

    def load(self):
        if not self._voice:
            self._voice = Kokoro(*(str(_voice_file(name)) for name in VOICE_HASHES))
            # The tone of one voice with most of the livelier intonation of another.
            self._style = self._voice.get_voice_style("bm_george").copy()
            lively = self._voice.get_voice_style("am_fenrir")
            self._style[..., 128:] += 0.85 * (lively[..., 128:] - self._style[..., 128:])
        return self._voice

    def sound(self, sentence):
        """One sentence as samples and their rate."""
        samples, rate = self.load().create(sentence, voice=self._style, speed=VOICE_SPEED, lang="en-gb")
        samples = np.asarray(samples, "float32").ravel()
        pitch = np.fft.rfftfreq(len(samples), 1 / rate)
        soften = 1 / np.sqrt(1 + (pitch / 7500) ** 4)  # takes the metallic edge off
        samples = np.fft.irfft(np.fft.rfft(samples) * soften, len(samples))
        samples *= 0.11 / max(1e-4, np.sqrt(np.mean(samples ** 2)))
        samples *= min(1, 0.97 / max(1e-4, np.abs(samples).max()))
        return np.append(samples, np.zeros(int(0.25 * rate))).astype("float32"), rate

    def say(self, text):
        if text := re.sub(r"[*_`#]", "", text).strip():
            self._stop.clear()
            self.speaking.set()
            self._queue.put(text)

    def stop(self):
        self._stop.set()

    def _run(self):
        while True:
            text = self._queue.get()
            try:
                if not self._stop.is_set():
                    self._on_change(True)
                    self._play(text)
            except Exception:
                logging.exception("Speaking failed")
            if self._queue.empty():
                time.sleep(0.3)  # let the sound leave the room before the microphone counts again
                self.speaking.clear()
                self._on_change(False)

    def _play(self, text):
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            if not re.search(r"\w", sentence):
                continue
            samples, rate = self.sound(sentence)
            with sounddevice.OutputStream(samplerate=rate, channels=1, dtype="float32") as out:
                for start in range(0, len(samples), 2048):
                    if self._stop.is_set():
                        out.abort()
                        return
                    out.write(samples[start:start + 2048].copy())


class Listener:
    """Waits for the name, then turns what follows into a command.

    on_state gets "listening", "heard" or "off"; on_mic gets whether the microphone is open right now.
    """

    def __init__(self, speaker, on_command, on_state, on_mic, on_level, on_error, is_open=lambda: False):
        self._speaker = speaker
        self._on_command, self._on_state, self._on_mic = on_command, on_state, on_mic
        self._on_level, self._on_error = on_level, on_error
        self._is_open = is_open  # while the window is open, the closing words work without the name
        self._model = None
        self._always = False
        self._talk = threading.Event()  # take the next sentence without the name
        self._open = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def load(self):
        if not self._model:
            self._model = WhisperModel("small.en", device="cpu", compute_type="int8", cpu_threads=6,
                                       download_root=str(DATA / "models"))
        return self._model

    def listen_for_name(self, on):
        self._always = on
        if on:
            self._open.set()
        else:
            self._talk.clear()
            self._open.clear()

    def talk_now(self):
        self._talk.set()
        self._open.set()

    def transcribe(self, audio):
        # No hint text with the name in it: that made the model hear "Jarvis" in similar words.
        parts, _ = self.load().transcribe(audio, language="en", beam_size=1, condition_on_previous_text=False)
        return " ".join(p.text.strip() for p in parts if p.no_speech_prob < 0.8).strip()

    @staticmethod
    def _speech(audio):
        if len(audio) < RATE // 4:
            return []
        return get_speech_timestamps(audio, VadOptions(min_silence_duration_ms=300, speech_pad_ms=100))

    def _run(self):
        while True:
            self._open.wait()
            try:
                self.load()
                self._session()
            except Exception as error:
                logging.exception("Listening failed")
                self._always = False
                self._open.clear()
                self._on_error(f"The microphone stopped working: {error}")
            finally:
                self._on_mic(False)
                self._on_state("off")

    def _session(self):
        blocks = queue.Queue()
        with sounddevice.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=BLOCK,
                                     callback=lambda data, *_: blocks.put(data[:, 0].copy())):
            self._on_mic(True)
            audio = np.zeros(0, "float32")
            awake = checked = named = False  # named: only the name woke it, so the name must be there
            deadline = 0
            while self._open.is_set():
                block = blocks.get(timeout=5)
                if self._speaker.speaking.is_set():  # do not listen to itself
                    audio, checked = audio[:0], False
                    deadline = time.monotonic() + WAIT_SECONDS
                    continue
                if self._talk.is_set():
                    self._talk.clear()
                    awake, named, audio = True, False, audio[:0]
                    deadline = time.monotonic() + WAIT_SECONDS
                    self._on_state("listening")
                audio = np.concatenate([audio, block])
                if awake:
                    self._on_level(min(1.0, float(np.sqrt(np.mean(block ** 2))) * 12))
                speech = self._speech(audio)
                if not speech:
                    audio = audio[-RATE // 2:]
                    if awake and time.monotonic() > deadline:
                        awake = False
                        self._finish()
                    continue
                start, end = speech[0]["start"], speech[-1]["end"]
                ended = len(audio) - end > SILENCE_SECONDS * RATE or len(audio) > MAX_SECONDS * RATE
                if not awake and not checked and (ended or end - start > 1.5 * RATE):
                    checked = True  # only the start of a sentence is checked, so background talk costs little
                    text = self.transcribe(audio[start:start + 3 * RATE])
                    if command_after_name(text) is not None:
                        awake = named = True
                        self._on_state("listening")
                    elif ended and self._is_open() and CLOSE_WORDS.fullmatch(text):
                        self._on_command(text)
                if not ended:
                    continue
                if awake:
                    self._on_state("heard")
                    text = self.transcribe(audio)
                    command = command_after_name(text)
                    if command is None and named:  # a false alarm
                        awake = False
                        self._finish()
                        audio, checked = audio[:0], False
                        continue
                    command = text if command is None else command
                    if re.search(r"\w", command):
                        awake = False
                        self._on_command(command)
                        self._finish()
                    else:
                        named = False
                        self._speaker.say("Yes?")
                        deadline = time.monotonic() + WAIT_SECONDS
                        self._on_state("listening")
                audio, checked = audio[:0], False

    def _finish(self):
        self._on_state("off")
        if not self._always and not self._talk.is_set():
            self._open.clear()
