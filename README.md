# Jarvis

A voice and text assistant that floats over your Windows apps. The AI, the voice and the hearing all run on this PC, with no account or key.

## Install

1. Install the two tools it needs, then open a new terminal:
   `winget install astral-sh.uv` and `winget install Ollama.Ollama`
2. In this folder, run:
   `powershell -ExecutionPolicy Bypass -File setup.ps1`

This downloads about 14 GB and puts a **Jarvis** icon on the desktop.

## Use

| To | Do this |
|---|---|
| Start | Double-click **Jarvis** on the desktop |
| Talk | He stays a small bubble in the corner. Say "Jarvis, zip the invoices folder in Documents", or "Jarvis" and wait for "Yes?" |
| Talk without the name | Ctrl+Alt+Space |
| Open the full window, to type or see the jobs | Click the bubble, or Ctrl+Alt+J |
| Stop it | Say "Jarvis, stop" while it works, or press the square button |
| Close the window | Say "close" or "I'm done" (no name needed while it is open), press Esc, or wait 20 seconds. Jarvis stays next to the clock |
| Turn the microphone off | Right-click the bubble |
| Quit | Right-click the bubble, then **Quit Jarvis** |

The bubble has **gold in it while the microphone is open**, and a crossed-out microphone when it is off. It grows while Jarvis listens, thinks, works or speaks. Sound is checked on this PC and never saved or sent. Jarvis does not listen while it is speaking.

It can find, list, read, open, move, rename, zip, unzip and delete files; open, switch, minimize, maximize and close apps; control music and volume; open a website; and send files to your server or phone.

## What it asks first

Deleting (always to the Recycle Bin), replacing a file, sending a file off the PC, opening a website, and every server command. A small card opens beside the bubble and you must click **Allow**; your voice cannot approve. It only works inside your user folder, and never in hidden folders, AppData or its own folder. It cannot run commands on this PC.

## Connect the home server

Jarvis uses Windows' own SSH with a key, so it never needs your server password. In a terminal, with your own name and address:

1. Make a key, if you have none (press Enter at each question): `ssh-keygen -t ed25519`
2. Copy it to a Linux server; you type the server password here: `type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh sam@192.168.1.20 "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys"`
3. Check that this signs in without a password: `ssh sam@192.168.1.20`
4. In Jarvis, open Settings and enter `sam@192.168.1.20`.

Files arrive in `jarvis-inbox` in your home folder on the server, in a new folder each time.

## Connect a phone

1. Windows blocks other devices by default. Run this once in PowerShell **as administrator**. It lets only your home network reach only this page:
   `New-NetFirewallRule -DisplayName "Jarvis phone page" -Direction Inbound -Protocol TCP -LocalPort 8765 -RemoteAddress LocalSubnet -Action Allow`
2. Press the phone button in Jarvis and scan the code, on the same Wi-Fi.
3. The phone warns about the certificate, because this PC made it itself. Check the address matches the one Jarvis shows, then continue.

Use the microphone on the phone's keyboard to dictate. Files you send from the phone arrive in `Downloads\From phone`. Remove a phone in Settings.

## Good to know

- Speech is English only.
- With the AI and the voice, Jarvis uses about 10 GB of graphics memory. Quit him before a heavy game. If the voice finds no room, he uses a simpler backup voice until the next start.
- The voice is `jarvis/voice.wav`, spoken by Chatterbox Turbo. The sample was made from a written description, not from a real person.
- Games in exclusive full screen hide the overlay. Use borderless window mode.
- The local AI can be wrong and knows nothing recent. The **Jobs** list shows what was really done.
- Settings, models and the log are in `C:\Users\MH\.jarvis`. The log records errors, not your commands.

## Tests

`.venv\Scripts\python -m pytest` (run `uv sync` first)
