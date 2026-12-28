"""Hearing and speaking, all on this PC. Sound is kept in memory only and never saved or sent."""
import gc
import hashlib
import logging
import queue
import re
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np
import sounddevice
import torch  # before faster_whisper, which brings a graphics library that torch cannot use
from faster_whisper import WhisperModel
from faster_whisper.vad import VadOptions, get_speech_timestamps
from huggingface_hub import snapshot_download
from kokoro_onnx import Kokoro

from .settings import DATA

RATE = 16000
BLOCK = RATE // 5
SILENCE_SECONDS = 0.8  # a pause this long ends a sentence
MAX_SECONDS = 20
WAIT_SECONDS = 8  # how long to wait for a command after "Yes?" or the talk key
VOICE_SAMPLE = Path(__file__).with_name("voice.wav")  # made from a written description, not a recording of a person
VOICE_MODEL = {"repo_id": "ResembleAI/chatterbox-turbo", "revision": "749d1c1a46eb10492095d68fbcf55691ccf137cd",
               "allow_patterns": ["*.json", "*.txt", "ve.safetensors", "t3_turbo_v1.safetensors", "s3gen_meanflow.safetensors"]}
VOICE_TONE = ((90, 2000, 3000, 4500, 9500), (0, 0, 2.5, 1.5, 1.5))  # Hz and dB: a little crisper
# The backup voice runs on the processor, for when the graphics card has no room.
BACKUP_FILES = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/"
BACKUP_HASHES = {
    "kokoro-v1.0.onnx": "beb0d1848dee9a49da392cc3df26958d46cfa35d321edf434f52949153f0df3a",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"}
BACKUP_SPEED = 1.15
VOICE_RATE = 48000  # what sound cards use, so Windows does not have to convert it
# It is boomy, with a hole from 300 to 2000 Hz, which sounds like it is under water. Measured against four clear voices.
BACKUP_TONE = ((90, 125, 200, 315, 2000, 3150, 5000, 8000, 9500), (-5, -5, -1, 5.5, 5.5, 2.5, 1.5, 1.5, 5))
# The name as the speech model spells it in different accents: Alfred, Alford, Elfred, Alfredo. It must start the sentence.
WAKE = re.compile(r"^\W*(?:(?:hey|hi|hello|ok|okay|yo)\W+)?[ae]l[ -]?f(?:re|or|er)[dt](?:o(?=\W*$))?\b\W*(.*)$", re.I | re.S)

# Only these exact phrases, so "close the calculator" is still a normal command.
CLOSE_WORDS = re.compile(
    r"\W*(?:ok|okay|thanks|thank you)?\W*(?:closes?|closing|close (?:it|yourself|the window)|i'?m (?:all )?done|i am (?:all )?done"
    r"|that'?s all|that is all|goodbye|bye)(?:\W+(?:now|alfred|thanks|thank you))*\W*", re.I)


def command_after_name(text):
    """'Hey Alfred, open Spotify.' -> 'open Spotify.'; just the name -> ''; no name -> None."""
    match = WAKE.match(text)
    return match[1].strip() if match else None


def speech_parts(text):
    """A short first part, so he answers quickly, then long parts, because the voice flows better in one go."""
    parts = []
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if not re.search(r"\w", sentence):
            continue
        if parts and len(parts[-1]) < (40 if len(parts) == 1 else 250):
            parts[-1] += " " + sentence
        else:
            parts.append(sentence)
    if parts and len(parts[0]) > 80 and (clause := re.match(r".{25,80}?[,;:](?=\s)", parts[0], re.S)):
        parts[:1] = [clause[0], parts[0][clause.end():].strip()]
    return parts


def pronounced(text):
    """Spellings that make the voice say the prayer names right."""
    for name, said in {"Fajr": "Fudger", "Dhuhr": "Zuhr", "Asr": "Ahser"}.items():
        text = re.sub(rf"\b{name}\b", said, text, flags=re.I)
    return text


def heard(text):
    """Put back the prayer names that speech recognition writes as other words."""
    for name, words in {"Fajr": "f[aeou]d?ger|faj[ae]r|fadger", "Dhuhr": "[dz]h?[ou]h?r|dh?uh?ur|(?<=pray )door|(?<=prayed )door", "Asr": "ass[ae]r|as[ae]r", "Maghrib": "mag+h?r[ei]+b"}.items():
        text = re.sub(rf"\b(?:{words})\b", name, text, flags=re.I)
    return text


def clearer(x, rate, tone):
    """The voice at VOICE_RATE with its tone corrected, and with the highs above 10 kHz that the models leave out."""
    size = len(x) * VOICE_RATE // rate
    hz = np.fft.rfftfreq(size, 1 / VOICE_RATE)
    sound = np.zeros(len(hz), complex)
    sound[:len(x) // 2] = np.fft.rfft(x)[:len(x) // 2]
    sound *= 10 ** (np.interp(np.log(hz + 1), np.log(tone[0]), tone[1]) / 20)
    sound[hz >= 9500] = 0
    source = sound.copy()
    for shift, volume in ((4500, 0.4), (9000, 0.15)):  # copies of 5 to 9.5 kHz, quieter the higher they go
        bins = round(shift * size / VOICE_RATE)
        band = (hz >= 5000 + shift) & (hz < 9500 + shift)
        sound[band] = source[np.flatnonzero(band) - bins] * volume
    return np.fft.irfft(sound, size) * (VOICE_RATE / rate)


def _backup_file(name):
    """The path of a voice file, downloaded and checked the first time."""
    path = DATA / "models" / name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".part")
        urllib.request.urlretrieve(BACKUP_FILES + name, part)
        with open(part, "rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != BACKUP_HASHES[name]:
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
        self._voice, self._loading = None, threading.Lock()
        self.asleep, self._own, self._move = False, None, lambda device: None
        threading.Thread(target=self._run, daemon=True).start()

    def load(self):
        with self._loading:
            if not self._voice:
                try:
                    self._voice = self._load_voice()
                except Exception:
                    logging.exception("The graphics card voice did not start, so the backup voice is used")
                    self._voice = self._load_backup()
            if self.asleep:
                self.asleep = False
                try:
                    self._move("cuda")
                except RuntimeError:  # most likely a game took the graphics memory
                    logging.exception("No room for the graphics card voice, so the backup voice is used until he has slept")
                    self._voice = self._load_backup()
            return self._voice

    def sleep(self):
        """Move the voice from the graphics card to normal memory. It is back in half a second; from disk takes 20."""
        with self._loading:
            self.asleep = True
            self._voice = self._own or self._voice
            self._move("cpu")
            gc.collect()
            torch.cuda.empty_cache()

    def _load_voice(self):
        from chatterbox.tts_turbo import ChatterboxTurboTTS  # takes seconds, and the window should not wait for it
        folder = DATA / "models" / "chatterbox-turbo"
        if not (folder / "ready").exists():
            snapshot_download(**VOICE_MODEL, local_dir=folder)
            (folder / "ready").touch()
        model = ChatterboxTurboTTS.from_local(folder, "cuda")
        with torch.no_grad():  # or 300 MB for training stays on the graphics card
            model.prepare_conditionals(VOICE_SAMPLE, norm_loudness=False)  # the file is at the right volume already

        # Only needed to learn the voice, and half a gigabyte of graphics memory. What stays is asked which card it is on.
        model.s3gen.tokenizer = torch.nn.Linear(1, 1).cuda()
        torch.cuda.empty_cache()

        def speak(text):
            torch.manual_seed(3)  # the same way of speaking every time
            return model.generate(text).numpy(), model.sr, VOICE_TONE

        def move(device):
            for part in (model.t3, model.s3gen, model.ve, model.conds):
                part.to(device)

        speak("Yes?")  # the first time is slow
        torch.cuda.empty_cache()
        self._own, self._move = speak, move
        return speak

    def _load_backup(self):
        model = Kokoro(*(str(_backup_file(name)) for name in BACKUP_HASHES))
        # The tone of one voice with the livelier intonation of another.
        style = model.get_voice_style("bm_george").copy()
        style[..., 128:] = model.get_voice_style("am_fenrir")[..., 128:]
        style[:18] = style[18]  # the styles meant for a single word sound flat and robotic

        def speak(text):
            speed = BACKUP_SPEED if len(text) > 12 else 1.0
            return *model.create(text, voice=style, speed=speed, lang="en-gb"), BACKUP_TONE

        return speak

    def sound(self, text):
        """Samples at VOICE_RATE, ending in one natural pause."""
        text = pronounced(text)
        voice = self.load()
        try:
            x, rate, tone = voice(text)
        except RuntimeError:  # most likely a game took the graphics memory
            logging.exception("The graphics card voice failed, so the backup voice is used until he has slept")
            self._voice = self._load_backup()
            x, rate, tone = self._voice(text)
        x = np.asarray(x, "float32").ravel()
        loud = np.flatnonzero(np.abs(x) > 0.01 * np.abs(x).max())
        x = x[max(0, loud[0] - rate // 100):loud[-1] + rate // 20]
        pause = 0.2 if re.search(r"[.!?]\W*$", text) else 0.05  # hardly any in the middle of a sentence
        x = np.append(x, np.zeros(int(pause * rate) + len(x) % 2, "float32"))
        x = x[:len(x) // 2 * 2]
        x = clearer(x, rate, tone)
        x *= 0.11 / np.sqrt(np.mean(x ** 2))
        return (x * min(1, 0.97 / np.abs(x).max())).astype("float32")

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
        ready = queue.Queue()

        def prepare():  # runs ahead of the sound, so there is no wait between sentences
            try:
                for part in speech_parts(text):
                    if self._stop.is_set():
                        break
                    ready.put(self.sound(part))
            except Exception:
                logging.exception("Making speech failed")
            finally:
                ready.put(None)

        threading.Thread(target=prepare, daemon=True).start()
        part = ready.get()
        if part is None:
            return
        with sounddevice.OutputStream(samplerate=VOICE_RATE, channels=1, dtype="float32", latency=0.15) as out:
            while part is not None:
                for start in range(0, len(part), 2048):
                    if self._stop.is_set():
                        out.abort()
                        return
                    out.write(part[start:start + 2048].copy())
                part = ready.get()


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
        self._cancel = threading.Event()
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

    def cancel(self):
        """Forget the sentence that is being heard now."""
        self._cancel.set()

    def talk_now(self):
        self._cancel.clear()
        self._talk.set()
        self._open.set()

    def transcribe(self, audio):
        # No hint text with the name in it: that made the model hear "Alfred" in similar words.
        parts, _ = self.load().transcribe(audio, language="en", beam_size=1, condition_on_previous_text=False)
        return heard(" ".join(p.text.strip() for p in parts if p.no_speech_prob < 0.8).strip())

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
                if self._cancel.is_set():
                    self._cancel.clear()
                    if awake:
                        awake, checked, audio = False, False, audio[:0]
                        self._finish()
                        continue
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
