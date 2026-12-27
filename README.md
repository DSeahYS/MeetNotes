# MeetNotes

A local Windows desktop meeting recorder, live transcriber, and notes app built with Python, `pywebview` (Edge WebView2), `faster-whisper`, and Ollama. No cloud services, no meeting bots, and no browser tabs.

![MeetNotes live transcription, rolling summary, and scratchpad](docs/screenshots/live-view.png)

## Screenshots

### Floating overlay (with screen-share stealth toggle)

![MeetNotes floating overlay expanded with live summary](docs/screenshots/floating-overlay.png)

### Workspace views

| Meeting Folders & shared context | Final minutes & quick exports |
| --- | --- |
| ![Meeting Folders view](docs/screenshots/folders-view.png) | ![History and final minutes view](docs/screenshots/history-view.png) |

| Local Ollama & Whisper models | Settings & overlay controls |
| --- | --- |
| ![Models view](docs/screenshots/models-view.png) | ![Settings view](docs/screenshots/settings-view.png) |

## Features

- Dual-track Windows audio capture via `PyAudioWPatch` (microphone as `You`, WASAPI loopback as `Others`) saved to 16 kHz stereo WAV.
- Local CUDA transcription via `faster-whisper` (`large-v3-turbo`, `float16`) with Silero VAD (`vad_filter=True`).
- Live rolling summaries, final structured minutes, and follow-up email drafting via local Ollama (`qwen3.5:9b` default, `num_ctx: 16384`, `think: false`).
- Meeting Folders with shared context:
  - Multiple meetings per folder with compact prior-meeting digests passed to live summaries, final minutes, and folder Q&A.
  - Importable `.md`, `.txt`, and `.docx` context docs (Word files extracted via stdlib `zipfile` + XML) with pin toggles and token budget preview.
  - Per-folder `glossary.txt` fed to both Whisper `initial_prompt` and the LLM system prompt.
  - Folder-scoped Q&A chat.
- Granola-style scratchpad merged with priority into final minutes.
- Editable meeting templates seeded in `data/templates/` (`general.md`, `one_on_one.md`, `standup.md`, `client_call.md`).
- Draggable always-on-top floating overlay (`54px` collapsed, expands upward to `212px` for live summary bullets) with Windows screen-share stealth toggle (`SetWindowDisplayAffinity` `WDA_EXCLUDEFROMCAPTURE` / `0x11`).
- Global bookmark hotkey (`Ctrl+Shift+M` via Win32 `RegisterHotKey`), live mic/loopback volume test (`Test Mic`), one-click Markdown export/copy, and optional close-to-tray behavior.

## Requirements

- Windows 11 with Microsoft Edge WebView2 Runtime.
- Python 3.12 (`uv` recommended).
- NVIDIA GPU with CUDA 12/13 drivers (falls back to CPU `int8` if CUDA init fails).
- [Ollama](https://ollama.com) running locally on `http://127.0.0.1:11434`.

## Setup

```powershell
uv venv --seed --python 3.12 .venv
.venv\Scripts\python.exe -m pip install "faster-whisper>=1.1.0,<2" "av<16" "nvidia-cublas-cu12" "nvidia-cuda-runtime-cu12" "PyAudioWPatch>=0.2.12.7,<0.3" "pywebview>=5.3" "pystray>=0.19" "pillow>=10" "httpx>=0.28" "pydantic>=2.10" "numpy>=1.26,<2.4" "pytest>=8.3"
ollama pull qwen3.5:9b
```

`av<16` avoids the PyAV `metadata_errors` incompatibility in `faster-whisper 1.2.1`. On Windows, if `ctranslate2` cannot locate `cublas64_12.dll`, add a `sitecustomize.py` inside `.venv\Lib\site-packages\` that prepends `.venv\Lib\site-packages\nvidia\*\bin` to `PATH`.

## Running

```powershell
# Create Desktop and Start Menu shortcuts (runs launch.pyw without a console window)
.\create_shortcut.ps1

# Or run directly
.venv\Scripts\pythonw.exe launch.pyw
```

Local runtime state lives under `data/` (ignored by git):

- `data/meetnotes.db` (SQLite WAL)
- `data/folders/<slug>/glossary.txt`, `docs/*.md`, `notes/*.md`
- `data/recordings/*.wav`
- `data/templates/*.md`

## Tests

```powershell
.venv\Scripts\pytest.exe tests -v
```

## Author

Built by **Dave Seah Yong Sheng** ([`@DSeahYS`](https://github.com/DSeahYS)), focused on space systems, autonomous operations, and local-first AI tools in Singapore.

- Repository: [https://github.com/DSeahYS/MeetNotes](https://github.com/DSeahYS/MeetNotes)

## License

MIT License. See [LICENSE](LICENSE).

