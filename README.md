# Alfred

A voice and text assistant that floats over your Windows apps. The AI, the voice and the hearing all run on this PC, with no account or key.

## Install

1. Install the two tools it needs, then open a new terminal:
   `winget install astral-sh.uv` and `winget install Ollama.Ollama`
2. In this folder, run:
   `powershell -ExecutionPolicy Bypass -File setup.ps1`

This downloads about 14 GB and puts a **Alfred** icon on the desktop.

### RTX 50 cards

On a newer card, such as an RTX 5060, the main voice does not start and Alfred speaks with a simpler backup voice. The rest works. To get the main voice, install a newer PyTorch after the setup (about 3.3 GB):

1. Quit Alfred.
2. In this folder, run:
   `uv pip install --python .venv\Scripts\python.exe torch==2.7.1 torchaudio==2.7.1 --index-url https://download.pytorch.org/whl/cu128`
3. Start Alfred again.

This has **not been tested on a real RTX 50 card yet**; please open an issue to say how it went. Running `setup.ps1` again puts the old version back, so repeat step 2 after an update. With 8 GB of graphics memory, the AI and the main voice do not fully fit together, so answers will be slower.

## Use

| To | Do this |
|---|---|
| Start | Double-click **Alfred** on the desktop |
| Talk | Say "Alfred, zip the invoices folder in Documents", or "Alfred" and wait for "Yes?" |
| Talk without the name | Ctrl+Alt+Space |
| Type, or see the jobs | Ctrl+Alt+J, or click the icon next to the clock. Scroll the jobs for older ones |
| Stop it | Say "Alfred, stop" while it works, or press the square button |
| Close the window | Say "close" or "I'm done" (no name needed while it is open), press Esc, or wait 20 seconds |
| Turn the microphone off | Right-click the icon next to the clock |
| Quit | Right-click the icon next to the clock, then **Quit Alfred** |

Alfred is only on screen when you say his name, press a shortcut or give him a job. He leaves by himself when he is done, and you can drag him anywhere. The icon next to the clock is always there: **bright blue while the microphone is open**, dark and crossed out when it is off. Windows may keep it behind the ^ arrow; drag it out to see it all the time. Sound is checked on this PC and never saved or sent. Alfred does not listen while it is speaking.

It can find, list, read, open, move, rename, zip, unzip and delete files; open, switch, minimize, maximize and close apps; control music and volume; open a website; and send files to your server or phone.

## Dashboard

Say "Alfred, open the dashboard", press Ctrl+Alt+D, or right-click the icon next to the clock. It shows the prayer times with a countdown, water, meals and walks, vitamins, today's workout, a to-do list, and how busy the PC is. The pencil on a card changes it.

Press Customize to make it your own: drag the cards into any order, make them wider or higher, hide the ones you do not need, and add as many as you like (up to 40 in all):

| Card | What it is for |
|---|---|
| Checklist | Things to tick off every day, with a reminder if you give them a time |
| Counter | Pages, coffees or push-ups, with a goal and reminders if you want them |
| List | Shopping, films, ideas. What you tick off leaves the list the next day |
| Note | Anything you want to keep in sight |
| Countdown | The days until an exam or a trip |
| Timer | Study, cooking, a break |
| Weekly plan | Classes, chores or meals, a different text for every day |
| Shortcuts | Buttons that open websites, folders and programs |

A hidden card keeps what is in it, but does not remind you.

Reminders appear in the corner and are said aloud. Answer with the buttons, or say "Alfred, done" or "Alfred, later". You can also tell him: "I drank 300 ml", "I prayed Asr", "I just finished lunch". Your own cards work too: "I read 12 pages", "add eggs to my shopping list", "start the study timer". A meal you report starts the wait for its walk; otherwise he uses the usual meal time.

Prayer times are calculated on the PC, without the internet. They start from the PC's time zone, so choose your city and compare one day with your mosque; every prayer can be moved by some minutes. A day ends at 3:00 at night, or at Fajr if that is earlier. Reminders only work while Alfred is running.

What you ticked today, your lists and your notes are in `daily.json` in the `.alfred` folder in your user folder. Of what you tick and count, only today is kept.

## What it asks first

Deleting (always to the Recycle Bin), replacing a file, sending a file off the PC, opening a website, and every server command. The rest of the screen goes dark, and you must click **Allow**; your voice cannot approve. It only works inside your user folder, and never in hidden folders, AppData or its own folder. It cannot run commands on this PC.

## Connect the home server

Alfred uses Windows' own SSH with a key, so it never needs your server password. In a terminal, with your own name and address:

1. Make a key, if you have none (press Enter at each question): `ssh-keygen -t ed25519`
2. Copy it to a Linux server; you type the server password here: `type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh sam@192.168.1.20 "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys"`
3. Check that this signs in without a password: `ssh sam@192.168.1.20`
4. In Alfred, open Settings, **Phone and server**, and enter `sam@192.168.1.20`.

Files arrive in `alfred-inbox` in your home folder on the server, in a new folder each time.

## Connect a phone

1. Windows blocks other devices by default. Run this once in PowerShell **as administrator**. It lets only your home network reach only this page:
   `New-NetFirewallRule -DisplayName "Alfred phone page" -Direction Inbound -Protocol TCP -LocalPort 8765 -RemoteAddress LocalSubnet -Action Allow`
2. In Alfred, open Settings, **Phone and server**, **Connect a phone at home**, and scan the code, on the same Wi-Fi.
3. The phone warns about the certificate, because this PC made it itself. Check the address matches the one Alfred shows, then continue.

To reach Alfred away from home, use [Tailscale](https://tailscale.com), a private network between your own devices. Nothing is opened to the internet.

1. On this PC: `winget install Tailscale.Tailscale`, then sign in with its icon next to the clock.
2. Install the Tailscale app on the phone and sign in with the same account.
3. In Alfred, choose **Connect a phone for anywhere, with Tailscale**, and scan the code. The phone needs Tailscale turned on to reach that address.

If Windows blocks it, repeat the firewall line above with `-RemoteAddress 100.64.0.0/10`. A home server in the same Tailscale network works too: enter its Tailscale name or address in Settings.

Use the microphone on the phone's keyboard to dictate. Files you send from the phone arrive in `Downloads\From phone`. Remove a phone in the same place.

## Good to know

- Speech is English only.
- With the AI and the voice, Alfred uses about 8 GB of graphics memory. After 5 minutes without use he sleeps: that drops to about 0.3 GB, and the voice waits in 2.4 GB of normal memory. His name, the shortcuts and a phone still reach him; the first answer then takes 10 to 20 seconds longer. If the voice finds no room, he uses a simpler backup voice until he has slept.
- The voice is `alfred/voice.wav`, spoken by Chatterbox Turbo. The sample was made from a written description, not from a real person.
- Games in exclusive full screen hide the overlay. Use borderless window mode.
- The local AI can be wrong and knows nothing recent. The jobs above the typing box show what was really done.
- Settings, models and the log are in `%USERPROFILE%\.alfred`. The log records errors, not your commands.

## Tests

`.venv\Scripts\python -m pytest` (run `uv sync` first)
