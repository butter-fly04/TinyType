# TinyType

TinyType is a Tiny and very fast and accurate offline voice typing tool for Linux desktops (Wayland and X11) with 75 languages that runs on any device even without a GPU, and uses very little memory that you will barely notice, while performing better than over 10 times of it's sized tools, thanks to [TinyASR](https://huggingface.co/TelegramMessenger/TinyASR). See the [benchmarks](https://dkaraush.github.io/tinyasr/benchmark.html)

TinyType uses:

- **TinyASR** models (`.tzf` / `.tzf.gz`), with a bundled Silero VAD
  (`tinytype/assets/silero_vad.onnx`) so no extra files are needed.
- **Sherpa ONNX** Zipformer transducers (offline or streaming) and Whisper
  models, discovered from folders on disk.
- **Python 3 + PySide6 (Qt Widgets)** for a native UI and tray icon.
- Linux paste/clipboard handling, X11/XTest fallback, tray menu, global-shortcut
  behaviour and model downloads implemented in Python.
- A warm dark visual layout (left sidebar, divided settings cards and a
  hardcoded teal accent `#00d3b8`). See **UI style** below.

## Quick start

TinyType requires Python 3.12+ (with its shared library, e.g. `python3-devel`
on Fedora or `libpython3-dev` on Debian/Ubuntu). Install the runtime
dependencies into a virtualenv:

```sh
python3 -m venv .venv
.venv/bin/pip install -e ".[sherpa]"
```

`tinyasr` pulls in PyAV/NumPy, and the `sherpa` extra adds Sherpa ONNX support
for Zipformer and Whisper models. Launch TinyType with:

```sh
./run.sh                 # GUI (uses $TINYTYPE_PYTHON, .venv, venv, then python3)
./run.sh --list-models   # list discovered models
./run.sh --transcribe-file speech.wav --model bn.tzf.gz
./run.sh --toggle-transcription
```

`run.sh` works from desktop shortcuts and from any working directory: it
resolves the repository directory and sets `PYTHONPATH` itself. Set
`TINYTYPE_PYTHON=/path/to/python` to use a different interpreter.
Alternatively install the package (`pip install -e .`) to get a `tinytype`
console script.

To launch TinyType by double-clicking (application menu or desktop shortcut):

```sh
./scripts/install_desktop.sh
```

That installs `~/.local/share/applications/tinytype.desktop`, the icon, a
`TinyType.desktop` desktop shortcut (when `~/Desktop` exists), and a
`~/.local/bin/tinytype` symlink to `run.sh`. It does not relabel any files.
Use the AppImage section below for a self-contained bundle.

By default models are scanned in `~/.local/share/tinytype/models`
(`$XDG_DATA_HOME/tinytype/models`), where the **Download selected** button on
the Model page saves downloaded models from
[TelegramMessenger/TinyASR](https://huggingface.co/TelegramMessenger/TinyASR/tree/main/models).
Existing `scan_dirs` entries keep working; change `scan_dirs` in settings or
use **Import file… / Import folder…** on the Model tab. File and folder pickers
use native XDG desktop portal dialogs when available. Importing does not copy
or move model files.

Standard directories used:

- Settings: `~/.config/tinytype/settings.json` (`$XDG_CONFIG_HOME`)
- Downloaded models: `~/.local/share/tinytype/models` (`$XDG_DATA_HOME`)
- Recordings: `~/.local/share/tinytype/recordings` (kept only with `keep_recordings`)
- Autostart entry: `~/.config/autostart/tinytype.desktop`

## AppImage

The app-specific AnyLinux recipe lives in `packaging/anylinux/` and is built
by `.github/workflows/anylinux-appimage.yml` on GitHub Actions (or with
`gh workflow run anylinux-appimage.yml`) inside the pkgforge Arch Linux
container. It uses `quick-sharun` and installs the application into `/usr`
before deployment. The bundle includes Python, PySide6/Qt (Core, Gui, Widgets
and DBus), TinyASR, Sherpa ONNX, NumPy, PyAV with its FFmpeg libraries (`ffmpeg-mini`,
so no `ffmpeg` CLI is required), and helper tools (`arecord`, `wl-copy`,
`wl-paste`, `kwtype`). Unused Qt bindings, Python packages, tests and type stubs
are trimmed to keep the AppImage small; app/tray/navigation icons are painted
in code, with three tiny SVG checkbox/chevron assets, and the accent is the
fixed teal `#00d3b8`.

`tinyasr==0.2.0` currently ships only an x86_64 wheel, so the workflow builds
an x86_64 AppImage. Pushing a change to `main` or running the workflow
manually creates/updates the GitHub release with the AppImage, its `.zsync`
update information and checksums.

Run the AppImage directly (`./TinyType-...AppImage`); if FUSE is unavailable,
use `./TinyType-...AppImage --appimage-extract-and-run`. Settings, models,
recordings and autostart entries still live under the standard XDG directories,
so they are shared with a source checkout. Desktop shortcuts and autostart
entries created from inside the AppImage use the AppImage file path
(`$APPIMAGE`) and a stable `Icon=tinytype`, never the temporary mount path.
The recipe never relabels files or uses SELinux `:z`/`:Z` mounts.

After downloading a built AppImage, run the smoke test (headless transcription
checks run when model/audio paths are supplied):

```sh
TINYTYPE_TEST_AUDIO=/path/to/speech.wav \
TINYTYPE_TEST_TINYASR_MODEL=/path/to/model.tzf.gz \
TINYTYPE_TEST_SHERPA_MODEL=/path/to/sherpa-model-dir \
packaging/smoke-test.sh dist/TinyType-*.AppImage
```

## Using TinyType

- **Sidebar** — a left rail switches between the Model, Paste &
  Input, Shortcut, History and Diagnostics pages; each page scrolls in a centred
  content column. The original tab set and all original controls are retained.
- **Model page** — holds the title, current status, Start/Stop and Cancel
  buttons, input level and Last transcript box, followed by model selection.
  The models table merges installed local models with the downloadable TinyASR
  catalog from
  [TelegramMessenger/TinyASR](https://huggingface.co/TelegramMessenger/TinyASR/tree/main/models)
  in one list with a Status column (`Installed`, `Not downloaded`,
  `Downloading…`, `Download failed`). Select a downloadable row and use
  **Download selected** (or double-click) to fetch it into the standard models
  directory with inline progress/cancel, SHA-256 verification when Hugging Face
  provides it, and automatic selection when done. Imported and installed models
  can be selected, refreshed, or removed from the list without deleting files.
  Options: language (where the model supports it), CPU threads, automatic model
  unloading (Never, Immediately, after 2/5/10/15 minutes, or after 1 hour;
  default after 5 minutes), and greedy decoding. The selected model is loaded
  on first use and unloaded when the chosen idle timeout is reached (or right
  after each interaction for Immediately), freeing GPU/CPU memory.
- **Paste & Input tab** — choose how transcripts are delivered:
  - `shift_insert` (default), `ctrl_v`, `ctrl_shift_v`: clipboard paste with
    save/restore. `shift_insert` also saves/writes/restores the PRIMARY
    selection, because many terminals paste PRIMARY on Shift+Insert.
    The temporary transcript write is marked sensitive (`wl-copy --sensitive`
    on Wayland, `x-kde-passwordManagerHint` via Qt on X11) so clipboard
    history managers such as Klipper do not record it; the saved clipboard is
    restored unchanged.
  - `direct`: type characters directly with `kwtype` / `wtype` / `dotool` /
    `ydotool` / `xdotool`.
  - `external_script`: run a program with the transcript as `$1`.
  - `none`: transcribe only (text stays in **Last transcript** and **History**).
  - Other options: typing tool for direct mode, delays before/after paste,
    clipboard handling (`dont_modify` restores the previous clipboard;
    `copy_to_clipboard` leaves the transcript on the clipboard as a normal
    copy), trailing space, auto-submit key.
  - Clipboard chords and auto-submit fall back to X11 XTest (`libX11` +
    `libXtst`) when no external tool (`dotool`, `ydotool`, `xdotool`, `wtype`)
    is installed. This works under KDE Wayland via XWayland (`DISPLAY`).
  - Application options: start minimized in the background (no window is
    created at launch; works with or without a system tray host), show tray
    icon, and start at login (XDG autostart file
    `~/.config/autostart/tinytype.desktop`).
- **Shortcut tab** — built-in global shortcut (default **Ctrl+Alt+Space**,
  push-to-talk: hold to record, release to stop), plus `hold_or_toggle` and
  `toggle` modes, a configurable hold threshold (default 300 ms),
  and ready-to-copy fallback commands for KDE Plasma, GNOME and Sway/Hyprland.
  On GNOME Wayland the built-in shortcut uses the XDG Desktop Portal
  GlobalShortcuts API (`Activated` starts recording, `Deactivated` stops and
  transcribes), so the desktop shows its shortcut setup/confirmation dialog
  and push-to-talk works even though GNOME blocks XWayland key grabbing.
  Elsewhere the shortcut is grabbed via the X11/XWayland root window.
  Each fallback row also has an **Apply** button that binds that action
  directly through the desktop GlobalShortcuts dialog, so users do not need
  to edit desktop shortcut settings manually. Portal bindings receive
  press/release edges, so the fallback recording shortcut follows the
  configured **Activation** mode (push-to-talk, hold-or-toggle, or toggle).
  **Copy** remains available for compositors without portal support.
  Click **Capture…** and press any key combination to record a binding instead
  of typing it; press Escape or click elsewhere to cancel. The existing global
  grabs are paused while capturing so a current shortcut cannot trigger
  recording accidentally. Optional **Next language** and **Next model**
  shortcuts can be captured in the same way (or cleared to disable them);
  they cycle Auto / the selected model's languages and the installed models
  while idle, showing the new choice in a notification.
- **History tab** — recent transcripts survive a failed paste; copy any row.
  Configurable limit (`history_limit`, default 5).
- **Diagnostics tab** — session type, detected helper tools, X11 XTest status,
  global shortcut status, effective paste/direct tool chains, paths, settings
  and warnings.
- **Tray** — right-click menu with: Start/Stop
  Recording, Copy Last Transcript, model submenu (single-select checked list;
  its label shows the active model name and updates immediately when the model
  changes), Unload Model, Language submenu (when the model supports languages),
  Settings… (`Ctrl+,`) and Quit (`Ctrl+Q`); while recording/transcribing it
  switches to Cancel, Stop & Transcribe (recording only), Copy Last Transcript,
  Settings… and Quit. Closing the window destroys its widget tree while
  leaving the controller, global shortcut and (when a tray host exists) tray
  resident; opening TinyType again or a shortcut/command creates a fresh
  window. This close-to-background behaviour is enabled by default even on
  GNOME where no system tray host is available. `--no-tray` or disabling
  **Show the system tray icon** makes closing quit.
  `--start-minimized` (with `--start-hidden` kept as an alias) starts in the
  background without creating the window. (Update checking is not included
  because TinyType has no updater/update feed.)
- **Icon and listening state** — a large, near-square outlined voice bubble with
  waveform bars in the Live Caption palette (about 88% of the canvas width and
  81% height, slightly wider than tall like Live Caption). The application icon
  has transparent surroundings and fills only the bubble interior with `#2f3439`
  behind the white outline and bars. The tray icon is a monochrome, unfilled outline (`#eeeeee` on dark
  panels, `#191919` on light ones). While listening/recording, the same
  silhouette turns Live Caption red (`#c42828`) in both the tray and window
  icon so the state is recognizable at a glance.

Recording is captured at 16 kHz mono with `arecord` and capped at 5 minutes.
Transcription and pasting run on a worker thread; the UI stays responsive.

## Shortcuts

TinyType registers its global shortcut itself using XGrabKey on the
X11/XWayland root window, which works under KDE Wayland while any app has
focus. No desktop shortcut needs to be added. The default is
**Ctrl+Alt+Space**; if a key is already owned by another program, TinyType
reports the conflict instead of stealing it. Change it on the Shortcut tab or
in settings.

Activation modes:

- `push_to_talk` (default): hold the shortcut to record, release to stop.
- `hold_or_toggle`: hold at least `hold_threshold_ms` (default 300 ms) to stop
  on release; a shorter tap keeps recording until the next press.
- `toggle`: press to start, press again to stop.

Two optional global shortcuts cycle the active input while idle: **Next
language** cycles Auto and the languages supported by the selected model, and
**Next model** cycles all installed/discovered models (resetting an
incompatible language to Auto). Both are disabled by default; configure them
on the Shortcut tab with the same **Capture…** flow. Switching while recording
or transcribing is ignored with a notification.

On a pure Wayland session without XWayland, or when the global shortcut is
unavailable, the desktop environment can own the shortcut and run a command
forwarded over the single-instance Unix socket
(`$XDG_RUNTIME_DIR/tinytype/tinytype.sock`):

- Toggle recording: `tinytype --toggle-transcription` (or
  `/path/to/TinyType-*.AppImage --toggle-transcription`)
- Next language: `tinytype --next-language`
- Next model: `tinytype --next-model`

Manually bound desktop custom shortcuts only receive a key-press trigger, so
the recording command toggles: press the same shortcut again to stop. Clicking
**Apply** on a fallback row instead binds it directly through the desktop
GlobalShortcuts portal, which sends press and release events; that binding
follows the configured Activation mode, including hold-to-record push-to-talk.

If TinyType is not running yet, `--toggle-transcription` starts it and begins
recording. `--cancel` remains available from the CLI and app Cancel button.
The process name is set to `tinytype`, so `pkill -USR2 -n tinytype` also
toggles recording. Launching `./run.sh` again while running shows the window.

The **Shortcut** tab has fallback steps for KDE System Settings and GNOME
Custom Shortcuts, Apply buttons that open the desktop shortcut dialog, and
copy buttons for manual setup.

## Required helper tools

TinyType falls back to X11 XTest through `libX11` and `libXtst` (no extra
Python packages). External tools are preferred when installed; otherwise
XTest handles paste chords and auto-submit on
X11/XWayland (including KDE Wayland). The AppImage includes copies of the
helpers available on its build host, while a source checkout uses tools from
`PATH` and `~/.local/bin`. The Diagnostics tab shows what is available and
which order will be used.

| Session | Clipboard paste (`shift_insert` / `ctrl_v` / `ctrl_shift_v`) and auto-submit | Direct typing |
| --- | --- | --- |
| KDE Wayland | `dotool`/`ydotool` if present, then X11 XTest via XWayland; `wl-copy`/`wl-paste` for clipboard read/write | `kwtype`, then `dotool`, `ydotool` |
| Other Wayland | `wtype` (not KDE/GNOME), `dotool`/`ydotool`, then X11 XTest if XWayland runs; `wl-copy`/`wl-paste` | `wtype`, `dotool`, `ydotool` |
| X11 | `xdotool`/`ydotool` if present, then X11 XTest (clipboard via Qt) | `xdotool`, `ydotool` |

`wtype` is skipped on KDE and GNOME because those compositors lack the needed
virtual-keyboard protocol. `ydotool` needs a running
`ydotoold` and `/dev/uinput` access (normally the `input` group); when
`YDOTOOL_SOCKET` is unset TinyType looks in `$XDG_RUNTIME_DIR`, `/tmp` and
`/run/ydotoold`.

Other tools:

- `arecord` (alsa-utils) for microphone capture.
- PyAV (the `av` Python package, with its FFmpeg shared libraries) for
  decoding audio files for Sherpa ONNX models; no `ffmpeg` CLI is required.
  TinyASR decodes internally.
- `wl-copy` and `wl-paste` (wl-clipboard) on Wayland for saving/restoring the
  clipboard and PRIMARY selection.

### kwtype on KDE Wayland

`kwtype` (https://github.com/Sporif/KWtype, MIT) is the preferred Direct typing
tool on KDE Wayland. Install it from your distribution if packaged, or build it
with `scripts/build_kwtype.sh`. The script uses a Fedora container (`podman` or
`docker`, default image `fedora:44`) to install the Qt 6 development packages
and compile KWtype, then installs the binary to `~/.local/bin/kwtype` (or an
explicit output path). It uses `--security-opt label=disable` rather than
relabeling mounted files.

If no paste tool is available, transcription still succeeds: the text appears
in **Last transcript** and **History**, and the status/tray shows the error.

## Headless CLI

```
tinytype [--toggle-transcription] [--cancel] [--next-language] [--next-model]
         [--start-minimized] [--start-hidden] [--no-tray] [--debug] [--version]
tinytype --list-models [--json] [--model MODEL]
tinytype --transcribe-file AUDIO [--model MODEL] [--json]
```

- `--list-models` prints discovered models with the selected one marked `*`;
  `--json` emits machine-readable output.
- `-f/--transcribe-file` transcribes an audio file headlessly (no GUI, no
  microphone, no paste), using the selected model or `--model`.
- GUI flags: `--toggle-transcription`, `--cancel`, `--next-language`,
  `--next-model`, `--start-minimized` (`--start-hidden` is an alias),
  `--no-tray`, `--debug`.

## Settings

Stored as JSON at `$XDG_CONFIG_HOME/tinytype/settings.json`
(`~/.config/tinytype/settings.json`), written atomically and saved as soon as
a control changes. Recordings are written under
`$XDG_DATA_HOME/tinytype/recordings` and deleted after transcription unless
`keep_recordings` is true.

Paste defaults on Linux: `paste_method = shift_insert`,
`paste_delay_ms = 60`, `paste_delay_after_ms = 500`,
`clipboard_handling = dont_modify`, `auto_submit = false`,
`append_trailing_space = false`, `typing_tool = auto`.

Shortcut and app defaults:
`transcribe_shortcut = ctrl+alt+space`, `next_language_shortcut = ""` and
`next_model_shortcut = ""` (optional, disabled by default),
`shortcut_activation = push_to_talk`, `hold_threshold_ms = 300`,
`history_limit = 5`, `start_minimized = false` (`start_hidden` is kept as a
legacy alias), `show_tray = true`, `autostart_enabled = false`,
`model_unload_timeout = min5`.


## Not included (v1)

Deliberately left out to keep the app small: live streaming preview/overlay,
sound feedback, LLM post-processing, an update checker, microphone/output
device selection and deleting downloaded models from the UI. Push-to-talk
shortcuts, autostart and model downloads are implemented. See `PLAN.md` for
implementation notes and current limitations.

## Development and tests

```sh
.venv/bin/python -m pytest -q
```

The suite covers settings, the paste/clipboard layer, single-instance
forwarding, model discovery, audio helpers, ASR engines, CLI, and offscreen Qt
UI/state-machine tests. Qt tests run with `QT_QPA_PLATFORM=offscreen`.

## License

TinyType is free software: you can redistribute it and/or modify it under the
terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version. See [LICENSE](LICENSE) for the full text (GPL-3.0-or-later).
