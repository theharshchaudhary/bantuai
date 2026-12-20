# Bantu AI: a JARVIS-style assistant for Windows

Type or speak, and Bantu does it on your computer: opens apps, finds and edits files, reads your screen, searches the web, sets reminders and takes meeting notes. Written in Python. Runs on free AI keys.

<p>
  <img src="docs/screenshots/chat.png" width="380" alt="Bantu adds up two invoices, then asks for approval before deleting a file">
  <img src="docs/screenshots/setup.png" width="400" alt="First-run setup asking for free Groq and Gemini keys">
</p>

Video walkthroughs: [Techy Guy on YouTube](https://www.youtube.com/@TechyGuynp)

## What it can do

| Area | Examples |
|---|---|
| Voice | Listens and talks back in English, Hindi and Nepali. Speak again to interrupt it |
| Files | Search, read PDF, Word and Excel, write, move, organise, zip |
| Apps and system | Open and close apps, volume, media keys, clipboard, screenshots, lock, shut down |
| Screen | Read or describe what is on screen, then click buttons and icons, type and scroll in any app |
| Instant commands | "Scroll down", "volume 40", "open YouTube", "remind me in 30 minutes to drink water" and simple sums run at once, with no AI request |
| Web | Search, news, read pages, control a browser, download files |
| Memory | Remembers facts, tasks, promises and people, and answers from documents you give it |
| Daily help | Reminders, weather, calendar, and a short "brief me" summary |
| Meetings | Records the mic and the call, then writes a transcript and summary |

Bantu asks before anything that changes your files, apps or accounts. Deleted files go to the Recycle Bin.

## Install

You need **Windows 10 or 11** and **Python 3.11 or 3.12** ([python.org](https://www.python.org/downloads/)). Tick "Add Python to PATH" when installing. Python 3.13 and newer do not work yet.

1. Download this project (**Code → Download ZIP**) and extract it.
2. Double-click **`start.bat`**. The first run installs everything, which takes a few minutes.
3. Follow the setup window. It links to the two free keys:
   - **Groq** for conversation and speech recognition: [console.groq.com/keys](https://console.groq.com/keys)
   - **Gemini** for seeing the screen: [aistudio.google.com/apikey](https://aistudio.google.com/apikey)

Your keys are saved in Windows Credential Manager, not in a file. One key is enough to start; both work best.

<details>
<summary>Install by hand instead</summary>

```bash
git clone https://github.com/theharshchaudhary/bantuai.git
cd bantuai
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python main.py
```
</details>

## Use it

- Click the floating orb to type, or press **Ctrl+Alt+Space** anywhere to speak.
- **Press Esc twice in any app to stop Bantu**, or click the stop button in the panel. A meeting recording keeps going.
- Right-click the tray icon for settings, meeting notes and quit.
- `main.py --cli` runs it in a terminal. `main.py "your question"` answers once and exits.

Try these:

- "Open Notepad and type a shopping list"
- "How many PDFs are in my Downloads folder?"
- "Remind me in 30 minutes to drink water"
- "What's the weather in Pokhara tomorrow?"
- "Look at my screen and explain this error"

## If something goes wrong

| Problem | Fix |
|---|---|
| "I'm getting no sound at all from your microphone" | The mic is muted. Press the mic key on your keyboard, or pick another microphone in Settings |
| "free limit reached" | Groq's free plan limits each minute. Bantu waits and carries on by itself |
| Install fails on `winsdk` | You are on Python 3.13 or newer. Install 3.11 or 3.12, delete the `.venv` folder and run `start.bat` again |
| Bantu stops talking | The voice service changed. Run `.venv\Scripts\python -m pip install -U edge-tts` |
| Esc twice does nothing | Windows hides keys from Bantu while an app running as administrator is in front. Click another window first, or use the stop button |
| Spoken Nepali is misheard | Speech recognition is weak for Nepali. Type it instead |

## How it works

```
main.py             starts the app
core/               the agent: AI providers, tool loop, memory, reminders, calendar, meetings
platform_desktop/   Windows tools: files, apps, screen, web, PowerShell
voice/              speech in (Whisper on Groq) and speech out (edge-tts)
ui/                 floating orb, chat panel, setup and settings (PyQt5)
tests/              run any file on its own, e.g. python tests/test_phase3.py
```

The AI model is given a list of tools and picks which to call. Bantu runs the tool, returns the result, and repeats until the task is done. Each tool is marked **automatic** or **ask first** in code, so the model cannot skip the question. If Groq reaches its limit, Bantu switches model or moves to Gemini.

Short everyday commands skip the AI completely. `core/instant.py` lists the exact phrases; anything else goes to the model.

To add a tool, write a Python function with a docstring and register it, as in `core/tools/builtin.py`.

## Privacy

Bantu has no server and no account. Your chats and notes stay on your PC in `%APPDATA%\BantuAI`. Whatever you ask, plus any file text, audio or screenshots needed to answer, goes to Groq or Google under your own key.

## License

[MIT](LICENSE). Built by [Harsh Chaudhary](https://harshchaudhary.com.np).
