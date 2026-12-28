# TinyType

Offline voice typing for Linux desktops (Wayland and X11), modelled on
[Handy](https://github.com/cjpais/Handy). Press a shortcut, speak, press it
again, and the transcript is typed or pasted into the focused application.

TinyType uses:

- **TinyASR** models (`.tzf` / `.tzf.gz`), with a bundled Silero VAD
  (`tinytype/assets/silero_vad.onnx`) so no extra files are needed.
- **Sherpa ONNX** Zipformer transducers (offline or streaming) and Whisper
  models, discovered from folders on disk.
- **Python 3 + PySide6 (Qt Widgets)** for a native, basic UI and tray icon.
- Handy's Linux paste/clipboard and shortcut design ported to Python.

## Quick start

The repository has a working virtualenv at `~/devel/python/venv` with PySide6,
`tinyasr`, `sherpa_onnx`, `numpy`, etc. Launch TinyType with:

```sh
./run.sh                 # GUI (uses ~/devel/python/venv/bin/python if present)
./run.sh --list-models   # list discovered models
./run.sh --transcribe-file speech.wav --model bn.tzf.gz
./run.sh --toggle-transcription
```

`run.sh` works from desktop shortcuts too: it resolves the repository directory
and sets `PYTHONPATH` itself. Set `TINYTYPE_PYTHON=/path/to/python` to use a
different interpreter. Alternatively install the package (`pip install -e .`)
to get a `tinytype` console script.

To launch TinyType by double-clicking (application menu or desktop shortcut):

```sh
./scripts/install_desktop.sh
```

That installs `~/.local/share/applications/tinytype.desktop`, the icon, a
`TinyType.desktop` desktop shortcut (when `~/Desktop` exists), and a
`~/.local/bin/tinytype` symlink to `run.sh`. It does not relabel any files.
Note that `~/.local/bin/kwtype` is not the GUI app: it is the headless KDE
Wayland key-injection helper used by Direct typing.

By default models are scanned in `~/devel/asr-models` (change `scan_dirs` in
settings or use **Import file… / Import folder…** on the Model tab). Importing
does not copy or move model files.

## Using TinyType

- **Model tab** — pick a model, import one, refresh, remove from the list
  (without deleting files). Options: language (where the model supports it),
  CPU threads, greedy decoding. The selected model stays loaded between
  dictations.
- **Paste & Input tab** — choose how transcripts are delivered:
  - `shift_insert` (default), `ctrl_v`, `ctrl_shift_v`: clipboard paste with
    save/restore. `shift_insert` also saves/writes/restores the PRIMARY
    selection, because many terminals paste PRIMARY on Shift+Insert.
  - `direct`: type characters directly with `kwtype` / `wtype` / `dotool` /
    `ydotool` / `xdotool`.
  - `external_script`: run a program with the transcript as `$1`.
  - `none`: transcribe only (text stays in **Last transcript** and **History**).
  - Other options: typing tool for direct mode, delays before/after paste,
    clipboard handling (`dont_modify` restores the previous clipboard;
    `copy_to_clipboard` leaves the transcript), trailing space, auto-submit key.
- **Shortcut tab** — ready-to-copy commands and instructions for KDE Plasma,
  GNOME and Sway/Hyprland.
- **History tab** — recent transcripts survive a failed paste; copy any row.
  Limit is `history_limit` (default 10).
- **Diagnostics tab** — session type, detected helper tools, effective
  paste/direct tool chains, paths, settings and warnings.
- **Tray** — start/stop, cancel, show window, quit. Closing the window hides to
  the tray when a tray is available; `--no-tray` or unavailable tray makes
  closing quit. `--start-hidden` starts in the tray.

Recording is captured at 16 kHz mono with `arecord` and capped at 5 minutes.
Transcription and pasting run on a worker thread; the UI stays responsive.

## Shortcuts on Wayland

Wayland has no global key grab for normal applications. Like Handy, TinyType
lets the desktop environment own the shortcut and runs a command that is
forwarded to the running app over a single-instance Unix socket
(`$XDG_RUNTIME_DIR/tinytype/tinytype.sock`):

- Toggle recording: `<path-to-TinyType>/run.sh --toggle-transcription`
- Cancel: `<path-to-TinyType>/run.sh --cancel`

If TinyType is not running yet, `--toggle-transcription` starts it and begins
recording. `--cancel` with nothing running does nothing. The process name is
set to `tinytype`, so `pkill -USR2 -n tinytype` also toggles recording (Handy's
signal shortcut). Launching `./run.sh` again while running shows the window.

The **Shortcut** tab has exact steps for KDE System Settings and GNOME Custom
Shortcuts, plus copy buttons.

## Required helper tools

TinyType does not bundle Handy's `enigo` fallback, so text input relies on
small external tools. The Diagnostics tab shows what is installed and which
chain will be used.

| Session | Clipboard paste (`shift_insert` / `ctrl_v` / `ctrl_shift_v`) | Direct typing |
| --- | --- | --- |
| KDE Wayland | `dotool` or `ydotool`; `wl-copy`/`wl-paste` (wl-clipboard) for clipboard read/write | `kwtype`, then `dotool`, `ydotool` |
| Other Wayland | `wtype`, `dotool` or `ydotool`; `wl-copy`/`wl-paste` | `wtype`, `dotool`, `ydotool` |
| X11 | `xdotool` or `ydotool` (clipboard via Qt) | `xdotool`, `ydotool` |

`wtype` is skipped on KDE and GNOME because those compositors lack the needed
virtual-keyboard protocol (same as Handy). `ydotool` needs a running
`ydotoold` and `/dev/uinput` access (normally the `input` group); when
`YDOTOOL_SOCKET` is unset TinyType looks in `$XDG_RUNTIME_DIR`, `/tmp` and
`/run/ydotoold`.

Other tools:

- `arecord` (alsa-utils) for microphone capture.
- `ffmpeg` for decoding audio for Sherpa ONNX models (TinyASR decodes internally).
- `wl-copy` and `wl-paste` (wl-clipboard) on Wayland for saving/restoring the
  clipboard and PRIMARY selection.

### kwtype on KDE Wayland

`kwtype` (https://github.com/Sporif/KWtype, MIT) was built locally from source
using the Qt 6 development tools in the `localhost/lumaplay-build:fedora44`
podman image and installed as `~/.local/bin/kwtype`. It is the preferred Direct
typing tool on KDE Wayland. `scripts/build_kwtype.sh` reproduces the build on
Fedora 44 (host needs `dnf download`, `rpm2cpio`, `cpio`, `curl`; no root
required).

If no paste tool is available, transcription still succeeds: the text appears
in **Last transcript** and **History**, and the status/tray shows the error.

## Headless CLI

```
tinytype [--toggle-transcription] [--cancel] [--start-hidden] [--no-tray]
         [--debug] [--version]
tinytype --list-models [--json] [--model MODEL]
tinytype --transcribe-file AUDIO [--model MODEL] [--json]
```

- `--list-models` prints discovered models with the selected one marked `*`;
  `--json` emits machine-readable output.
- `-f/--transcribe-file` transcribes an audio file headlessly (no GUI, no
  microphone, no paste), using the selected model or `--model`.
- GUI flags: `--toggle-transcription`, `--cancel`, `--start-hidden`, `--no-tray`,
  `--debug`.

## Settings

Stored as JSON at `$XDG_CONFIG_HOME/tinytype/settings.json`
(`~/.config/tinytype/settings.json`), written atomically and saved as soon as
a control changes. Recordings are written under
`$XDG_DATA_HOME/tinytype/recordings` and deleted after transcription unless
`keep_recordings` is true.

Paste defaults follow Handy on Linux: `paste_method = shift_insert`,
`paste_delay_ms = 60`, `paste_delay_after_ms = 500`,
`clipboard_handling = dont_modify`, `auto_submit = false`,
`append_trailing_space = false`, `typing_tool = auto`.

## Not included (v1)

Deliberately left out to keep the app small: live streaming preview/overlay,
sound feedback, push-to-talk key-hold via a global hook, LLM post-processing,
in-app model downloads and autostart management. See `PLAN.md` for the port
map against Handy and current limitations.

## Development and tests

```sh
/home/peng-fed/devel/python/venv/bin/python -m pytest -q
```

The suite covers settings, the Handy paste/clipboard port, single-instance
forwarding, model discovery, audio helpers, ASR engines, CLI, and offscreen Qt
UI/state-machine tests. Qt tests run with `QT_QPA_PLATFORM=offscreen`.
