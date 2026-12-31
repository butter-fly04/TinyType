# TinyType — plan & work log

Voice typing app for Linux (X11 + Wayland). Press a shortcut, speak, and the
transcript is typed/pasted into the focused app.

## Decisions

- **Python 3 + PySide6 (Qt Widgets)** — the existing venv already ships PySide6, `tinyasr`,
  `sherpa_onnx`, `PyAudio`, `av` and `numpy`. A basic native Qt Widgets UI is the v1 target.
- **ASR backends**
  - TinyASR `.tzf` / `.tzf.gz` models through the `tinyasr` package
    (`Model(path, vad=..., offline=True, threads=N)` + `transcribe(wav)`).
  - Sherpa ONNX Zipformer (offline + streaming transducer) and Whisper, ported from
    `Local-ASR/asr_models.py`, `asr_worker.py` and `transcribe_bangla.py`.
  - `tinytype/assets/silero_vad.onnx` is bundled so TinyASR works without pointing at Local-ASR.
- **Linux text input & clipboard** — clipboard save/restore (including PRIMARY),
  direct typing helpers, X11 XTest fallback and D-Bus/Wayland support implemented in
  Python.
- **Shortcuts** — On GNOME Wayland TinyType uses the XDG Desktop Portal
  `org.freedesktop.portal.GlobalShortcuts` API (`dbus_next` over the session D-Bus),
  which reports press/release as `Activated`/`Deactivated` so push-to-talk works even
  though GNOME blocks XWayland key grabbing; the desktop shows its shortcut
  setup/confirmation dialog automatically. Elsewhere it grabs the shortcut through
  X11/XWayland (`XGrabKey` on the root window), which works under KDE Wayland without
  desktop configuration; portal failure on GNOME falls back to X11 and reports both
  errors if neither works. `TINYTYPE_SHORTCUT_BACKEND=portal|x11` forces a backend for
  testing. Default is `ctrl+alt+space`, with activation modes `push_to_talk`
  (default), `hold_or_toggle` and `toggle`, plus `hold_threshold_ms = 300`. If the key
  is already grabbed by another program, TinyType reports the conflict instead of
  stealing it. Optional `next_language_shortcut` and `next_model_shortcut` bindings
  (disabled by default) cycle Auto/supported languages and installed models while
  idle; the same actions are available as `--next-language` / `--next-model` for
  Wayland desktop shortcuts. Fallback: desktop-environment commands
  `tinytype --toggle-transcription` / `--cancel` (or `pkill -USR2 -n tinytype`)
  forwarded over the single-instance Unix socket for pure Wayland. Those desktop
  custom-shortcut commands only receive key presses, so they toggle; GNOME Wayland
  users should use the built-in portal shortcut for hold-to-record push-to-talk.
- **State**: recording is done with `arecord` (16 kHz mono S16_LE), like Local-ASR.
  Transcription runs in a worker thread after recording stops; no live overlay yet.

## Implementation map

| Reference area | TinyType module |
| --- | --- |
| `src-tauri/src/clipboard.rs` (`try_send_key_combo_linux`, `try_direct_typing_linux`, `type_text_via_*`, `send_key_combo_via_*`, `paste_via_clipboard`, `paste_as_configured`, ydotool syntax detection) | `tinytype/paste.py` |
| `src-tauri/src/primary_selection.rs` | `tinytype/paste.py` (`WaylandClipboard` primary helpers) |
| `src-tauri/src/input.rs` (`send_paste_*`, `send_return_key`, enigo X11/XTest fallback) | `tinytype/paste.py`, `tinytype/x11.py` (XTest via ctypes libX11/libXtst) |
| `src-tauri/src/shortcut/` + `transcription_coordinator.rs` (XGrabKey/Tauri global shortcut, activation modes) | `tinytype/global_shortcut.py`, `tinytype/x11.py`, `tinytype/app.py`, `tinytype/portal_shortcut.py` |
| `src-tauri/src/utils.rs` (`is_wayland`, `is_kde_wayland`, `is_gnome_wayland`) | `tinytype/paste.py` |
| `src-tauri/src/signal_handle.rs` (SIGUSR2 only on Linux) | `tinytype/app.py` + `tinytype/single_instance.py` |
| `src-tauri/src/cli.rs` / `lib.rs` single-instance forwarding | `tinytype/cli.py` + `tinytype/single_instance.py` |
| `src-tauri/src/settings.rs` paste/clipboard/shortcut/app defaults | `tinytype/config.py` |
| `src-tauri/src/tray.rs` + `lib.rs` tray menu items and layouts | `tinytype/ui/tray_menu.py`, `tinytype/ui/main_window.py` |
| `src-tauri/src/managers/model.rs` + `managers/model/download.rs` (Hugging Face catalog, progress, SHA verification, app-data models dir) | `tinytype/downloads.py`, models list in `tinytype/ui/main_window.py` |

Linux defaults: paste method `shift_insert`, paste delay before 60 ms, delay after
500 ms, clipboard handling `dont_modify`, no trailing space, no auto-submit. TinyType
falls back to XTest on X11/XWayland via ctypes `libX11`/`libXtst` for key injection when
no native tool works, so Ctrl+V / Ctrl+Shift+V / Shift+Insert and auto-submit work on
KDE Wayland without dotool/ydotool/wtype. Direct typing still uses the external tools
(`kwtype` on KDE). See "Tooling notes" below.

## Milestones

- [x] **M1 Scaffold & settings** — git repo, plan, `pyproject.toml`, `config.py`, tests.
- [x] **M2 Paste/clipboard layer** — `paste.py` + unit tests (order of operations, restore on
      failure, primary selection only for Shift+Insert, tool fallback chains, ydotool syntax).
- [x] **M3 Single instance, CLI, signals** — Unix socket forwarding, SIGUSR2, `--toggle-transcription`,
      `--cancel`, `--start-hidden`, `--no-tray`, `--transcribe-file`, `--version`; tests.
- [x] **M4 Audio + ASR engines** — `audio.py` (arecord), `models.py` + `recognizer.py` (TinyASR,
      Sherpa zipformer offline/streaming, Whisper) ported from Local-ASR; tests/smoke runs.
- [x] **M5 Qt Widgets UI + tray** — status/control header, tabs (Model, Paste & Input, Shortcut,
      History, Diagnostics), tray menu, settings persistence, state machine; offscreen smoke tests.
- [x] **M6 Wire up, docs, manual verification** — README (KDE/GNOME shortcut setup, tool
      requirements), end-to-end checks with real models, notes on anything skipped.
- [x] **M7 Desktop launcher** — application menu entry, SVG icon, desktop shortcut,
      `~/.local/bin/tinytype` symlink; kwtype clarified as CLI helper; no-relabel build.
- [x] **M8 Shortcuts & XTest paste fallback** — X11 XTest paste/auto-submit fallback
      (`tinytype/x11.py`), built-in XGrabKey global shortcut with activation modes
      (`push_to_talk` default, `hold_or_toggle`, `toggle`, hold threshold), configurable
      binding defaulting to `ctrl+alt+space`, conflict reporting, plus history limit,
      start-hidden/show-tray toggles and XDG autostart.
- [x] **M9 Tray menu & model downloads** — right-click tray menu with idle/busy
      layouts (version, Copy Last Transcript, model submenu, Unload Model, Language submenu,
      Settings…, Quit, Cancel while busy) in `tinytype/ui/tray_menu.py`; TinyASR model browser
      and downloader backed by Hugging Face (`TelegramMessenger/TinyASR/models`) with live
      catalog + built-in fallback, progress/cancel and SHA-256 verification
      (`tinytype/downloads.py`, inline model list in `tinytype/ui/main_window.py`);
      default model scan dir is now the XDG data directory (`$XDG_DATA_HOME/tinytype/models`), while existing custom
      scan dirs keep working and downloaded models register that directory automatically.
- [x] **M10 Tray single-select model menu & tab layout cleanup** — model and language
      submenus use exclusive `QActionGroup`s, update check marks and submenu labels in place
      from controller signals (including tray backends without `aboutToShow` / DBus menus),
      and rebuild on the next event-loop turn; main window puts the tab bar at the top and
      moves the title/status, Start/Stop, Cancel, input level, hint and Last transcript into
      the Model page.
- [x] **M11 Voice-bubble icon & Live Caption palette** — replaced the generic blue circular
      mic icon with an outlined voice bubble and waveform bars; the SVG and application icon
      have a transparent background and fill only the bubble interior (`#2f3439`) with white
      outline/bars, while the tray icon is a monochrome unfilled outline (`#eeeeee` dark /
      `#191919` light); listening/recording turns the same silhouette red (`#c42828`) in the
      tray and window icon; regression tests in `tests/test_icons.py`.
- [x] **M12 Larger square icon & no tray version label** — enlarged the voice bubble to
      a 56x56 outer footprint (88% of the 64 px canvas, 4 px margins) with a taller body
      and waveform like Live Caption's near-square icon; removed the version label from
      the tray menu and the version from the tray tooltip; tests updated.
- [x] **M13 Slightly shorter icon proportions** — trimmed the bubble height to an
      approximately 56x52 footprint (slightly wider than tall, matching Live Caption's
      221x211 shape) and tightened the waveform bars; tests assert the aspect ratio.
- [x] **M14 Desktop menu icon refresh** — desktop entry now uses the standard icon theme
      name `Icon=tinytype` (with the SVG installed into hicolor) instead of an unchanged
      absolute source path; reinstall with `scripts/install_desktop.sh` and rebuild KDE's
      sycoca cache so the application menu picks up icon changes.
- [x] **M15 Sensitive temporary transcript clipboard write** — clipboard paste marks the
      temporary transcript as sensitive so clipboard managers such as Klipper do not add
      dictation text to history: `WaylandClipboard.write_text(..., sensitive=True)` runs
      `wl-copy --sensitive -- <text>` (falling back to plain `wl-copy` on older
      wl-clipboard), and the Qt/X11 backend sets `x-kde-passwordManagerHint=secret` on a
      `QMimeData`. Restoring the saved clipboard and explicit `copy_to_clipboard` remain
      normal non-sensitive writes. Tests cover the flag, fallback, and Qt MIME hint.
- [x] **M16 UI restyle (experiment branch `experiment/ui-style`, `main`
      untouched at M15)** — added `tinytype/ui/theme.py` (warm dark `#2c2b29` palette,
      Fusion style, QSS) and `tinytype/ui/sidebar.py` (178 px left rail with painted icons
      and a centred scrollable page column exposing a `QTabWidget`-like API). Main window
      uses uppercase section headings outside one bordered rounded card per section, hairline
      dividers between title-left/control-right rows, no per-setting borders and no nested
      boxes for status/Last transcript. The models table fills its card edge-to-edge with no
      inner border, shows twelve rows without its own scrollbar, separates installed and
      downloadable models with a hairline divider plus uppercase “Not installed” header,
      highlights hovered rows, marks the active model with an accent check icon and bold text,
      and no longer prints a “Selected model: …” path line. Installed local models and the
      Hugging Face TinyASR catalog share one list with Status, inline download progress/cancel,
      and no separate download dialog. The Shortcut page instructions expand to their full
      content height so users see all instructions without scrolling inside the box. The
      “Use the global shortcut …” hint was removed from the top of the Model page. All
      original tabs, controls, labels and information are retained; no features were added.
- [x] **M17 UI follow-up on `experiment/ui-style`** — accent is fixed teal
      (`#00d3b8`, strong `#007a70`) for active navigation, primary buttons,
      checkboxes, focus, progress and selection; selected-model check/bold styling uses the
      accent. A custom delegate paints full-row hover (`#444240`) across all table columns.
      Model page gains automatic model unloading (`model_unload_timeout` options
      Never, Immediately, after 2/5/10/15 minutes, after 1 hour; default 5 minutes) with a
      10-second controller idle check that skips busy states and unloads immediately after an
      interaction for `immediately`. `QFileDialog` calls use native XDG portal dialogs by
      selecting Qt's `xdgdesktopportal` platform theme when no override is set. Tests cover
      the accent, rendered full-row hover, unload timeout behavior/UI, and portal theme setup.

## Tooling notes / known gaps (updated as we go)

- **kwtype on KDE Wayland** — Sporif/KWtype (MIT) is the preferred KDE Wayland direct-typing
  helper. `scripts/build_kwtype.sh` builds it in a Fedora container (`podman` or `docker`,
  default `fedora:44`) and installs it to `~/.local/bin/kwtype`; no pre-built local image or
  host download tools are required. The build container runs with
  `--security-opt label=disable` and plain mounts, so it does not relabel host files under
  SELinux.
- **Desktop launcher**: `scripts/install_desktop.sh` installs
  `~/.local/share/applications/tinytype.desktop`, an SVG icon, a `~/Desktop/TinyType.desktop`
  shortcut and `~/.local/bin/tinytype`. The entry uses `Icon=tinytype` from the hicolor
  theme; after changing the SVG, run the installer and `kbuildsycoca6 --noincremental` so
  KDE's application menu drops its cached icon. Double-clicking `kwtype` cannot open
  TinyType because `kwtype` is a CLI helper, not the GUI.
- **Host tools on 2026-12-28**: `wl-copy`/`wl-paste`, `arecord` and the new `kwtype`
  are present. `wtype`, `dotool`, `ydotool`, `xdotool` are not. Audio-file
  decoding for Sherpa models uses the PyAV Python package and its bundled
  FFmpeg shared libraries; the `ffmpeg` CLI is not required. Ctrl+V and other paste
  chords work through XTest under KDE Wayland; TinyType uses `libX11`/`libXtst` for this
  path. Direct typing works with `kwtype`. `ydotool` needs root to install, a running
  `ydotoold` and `/dev/uinput` access (`input` group).
- **Global shortcut verification**: XGrabKey under XWayland confirmed to grab the free default
  `ctrl+alt+space` and report a BadAccess conflict for an already-held `ctrl+space`
  instead of stealing it. Injected XTest press/release was received by the listener.
- **Microphone unavailable on host**: `arecord` fails with
  `audio open error: Host is down`. Recording startup/error handling, state transitions and
  cleanup were verified with fake recorders in tests and with the live `arecord` failure path;
  real end-to-end microphone capture could not be verified here.
- **Headless smoke**: `--list-models` (text/JSON) and `--transcribe-file` against a sample
  WAV file with `bn.tzf.gz` returned the expected transcript. Offscreen GUI launch, socket
  forwarding (`--toggle-transcription`, `--cancel`), relaunch `--show`, `SIGUSR2` and
  graceful `SIGTERM`/socket cleanup were verified.
- Clipboard-image restore is approximated with generic MIME snapshot/restore via
  `wl-paste`/`wl-copy` on Wayland and `QMimeData` on X11.
- **Tray menu & model downloads verification**: offscreen tests cover the idle/busy tray
  layouts, model/language submenus, Unload Model, Copy Last Transcript, merged installed +
  catalog model list, inline download progress/errors/catalog fallback and XDG
  destinations. Live Hugging Face catalog fetch returned 38 TinyASR `.tzf.gz` models with
  sizes/SHA-256; XDG model dir (`~/.local/share/tinytype/models`) is created on download.
  "Check for Updates..." is omitted because TinyType has no updater/update feed.
- **M10 verification**: tests confirm model/language submenus stay single-select, the Model
  submenu label updates immediately from tray or main-window selection, signal-driven menu
  updates work without `aboutToShow`, and the tab widget is the only top-level window item
  with status/recording/Last transcript controls inside the Model page.
- **M11 verification**: icon tests check the Live Caption SVG palette, transparent pixels
  outside the bubble and only-inside fill for the app icon, unfilled monochrome tray outline
  in dark/light themes, and red listening/recording state for tray and app icons.
  M12 adds bounds checks (large, near-square footprint) and verifies the tray menu has
  no version entry; M13 tunes the footprint to about 56x52 (slightly wider than tall).
- **`kwtype` vs TinyType**: `~/.local/bin/kwtype` is the separate KWtype CLI helper
  (Sporif/KWtype, MIT) built for KDE Wayland direct typing. TinyType invokes it only as
  an optional text-injection tool; TinyType's own launcher is `~/.local/bin/tinytype`.
- **Sensitive clipboard verification**: `wl-clipboard 2.2.1` exposes
  `x-kde-passwordManagerHint` for `wl-copy --sensitive`; a unique marker written through
  `WaylandClipboard.write_text(marker, sensitive=True)` was readable on the clipboard and
  did not appear in `~/.local/share/klipper/history3.sqlite` after 1.1 s, and the saved
  original clipboard restored intact. Explicit Copy buttons and `copy_to_clipboard` paste
  handling still leave normal clipboard entries.
- **Background-memory lifecycle**: starting minimized never imports/constructs the
  `MainWindow`; closing to the tray destroys the entire window widget tree, disconnects
  long-lived controller signals, cancels UI timers/downloads, reclaims Python/native
  allocator pages, and the next show recreates the window from settings/controller.
  `--start-minimized` and the "Start minimized in the system tray" setting are added;
  `start_hidden` / `--start-hidden` remain compatible aliases. `numpy` is imported
  lazily only when audio decoding needs it, reducing the resident tray-only footprint.
- **M16/M17 verification**: full offscreen suite passes with the sidebar layout (original
  controls retained, merged installed/catalog list with inline downloads, section header
  and full-row rendered hover, 12-row table height, auto-height shortcut instructions,
  auto-unload options, portal theme setup); theme/layout regression test checks the
  `#2c2b29` background, teal accent, and section-level `settingsGroup` cards rather than
  per-setting boxes or `QGroupBox`es.
- Not implemented (deliberately, v1): live streaming preview/overlay, sound feedback, LLM
  post-processing, app updater, deleting downloaded models from the UI, model
  accuracy/benchmark ratings, onboarding flow, microphone/input and output device
  selectors, channel selector, audio feedback/volume controls, live transcript overlay,
  update checker, UI model deletion/import from a separate model directory, recording
  retention, history playback/transcribe-files UI, experimental settings, UI language
  selection and translation, and tray "Check for Updates".
- **M17 portability, license and AppImage** — GPL-3.0-or-later license metadata and full
  `LICENSE` added; launcher, desktop installer, model lookup and docs no longer hardcode a
  user's virtualenv or model paths. The initial Fedora-native onedir PyInstaller AppImage
  bundled Python, PySide6/Qt, TinyASR, Sherpa ONNX, NumPy, PyAV and helper tools, but at
  ~210 MB it was rejected as too large. AppImage autostart uses `$APPIMAGE` and
  `Icon=tinytype`.
- [x] **M18 Portable lightweight AnyLinux AppImage** — replaced the Fedora/PyInstaller recipe
      with an app-specific pkgforge AnyLinux recipe under `packaging/anylinux/` and
      `.github/workflows/anylinux-appimage.yml` (x86_64 because `tinyasr==0.2.0` ships only an
      x86_64 wheel). Uses `ghcr.io/pkgforge-dev/archlinux:latest`, `anylinux-setup-action`,
      `quick-sharun` and `get-debloated-pkgs --add-common --prefer-nano ffmpeg-mini`. Builds
      KWtype from source before debloating Qt6, installs TinyASR/Sherpa pinned wheels with
      `--no-deps`, bundles Python, PySide6/Qt (Core/Gui/Widgets/DBus), NumPy, PyAV with
      `ffmpeg-mini` libraries, and helper tools (`arecord`, `wl-copy`, `wl-paste`, `kwtype`).
      Trims unused Python packages, Qt bindings, type stubs, tests and stdlib pieces to keep
      the AppImage small; no SELinux relabeling or `:z`/`:Z` mounts. Replaced the `ffmpeg` CLI
      decoder with PyAV (`tinytype.recognizer.load_audio`), updated diagnostics to report the
      PyAV decoder, kept the small QSS checkbox/chevron SVG assets (app/tray/nav icons painted
      in code; accent fixed to teal `#00d3b8`), updated smoke test/docs, and added workflow artifact/release
      publishing. AppImage smoke-tested with TinyASR and Sherpa transcription, helper tools,
      offscreen GUI startup and extract-and-run fallback.
- [x] **M19 Settings persistence, ALSA plugins, GNOME background & shortcut capture** —
      fixed boolean settings being reset by the int branch in `Settings.load()`;
      bundle `libasound_module_conf_pulse.so`, `ctl_pulse.so` and `pcm_pulse.so`
      with the PulseAudio ALSA config so `arecord` works in the AppImage on
      PulseAudio/PipeWire desktops; keep background residency and start-minimized
      independent of tray-host availability (fixes closing on GNOME, where
      `--show` or a relaunch reopens the window); added a **Capture…** button in
      the Shortcut tab that pauses the global grab, captures a key combination,
      validates/normalizes it and reports inline errors (Escape/focus loss
      cancels).
- [x] **M20 Language/model switching shortcuts (issue #1)** — added optional
      `next_language_shortcut` and `next_model_shortcut` settings, captured/cleared
      on the Shortcut tab with the existing click-and-press UI, and generalized the
      Controller listener management to run multiple XGrabKey listeners while
      preserving the primary shortcut status. Next language cycles Auto plus the
      selected model's supported languages; next model cycles installed models and
      resets an unsupported language to Auto; both ignore switching while busy and
      notify with the new choice. Added `--next-language` / `--next-model` CLI and
      single-instance fallback commands, Model-tab combo sync from external language
      changes, docs and regression tests.
- [x] **M21 Wayland push-to-talk via XDG GlobalShortcuts portal** — added a
      pure-Python `dbus_next` portal backend (`tinytype/portal_shortcut.py`) that
      registers the app id, creates a GlobalShortcuts session, binds the recording and
      optional language/model shortcuts (with Shortcuts XDG `preferred_trigger` hints)
      and reports `Activated`/`Deactivated` edges into the Controller on the Qt thread.
      On GNOME Wayland this is preferred automatically so the desktop portal shows the
      setup/confirmation UI and push-to-talk works despite GNOME blocking XWayland
      `XGrabKey`; KDE Wayland keeps the existing X11/XWayland path, and
      `TINYTYPE_SHORTCUT_BACKEND=portal|x11` overrides selection. Portal
      cancellation/failure falls back to X11 and reports both failures when neither
      works; status/notification text, Shortcut-tab and README instructions explain
      the portal setup and clarify that desktop custom-shortcut fallback commands are
      toggle-only. Bundled `dbus-next==0.2.3` in `pyproject.toml` and the AnyLinux
      recipe (retained by the site-packages pruning and sanity-checked in the AppImage
      build), added unit/controller/packaging tests. Version bumped to **0.3.0** for
      this milestone.
- [x] **M22 Fallback apply buttons, no cancel fallback, version 0.3.0** — removed the
      fallback Cancel shortcut row and its KDE/GNOME instructions (the same toggle
      command starts and stops recording); added per-row **Apply** buttons for Toggle
      recording, Next language and Next model that bind those actions directly through
      the desktop GlobalShortcuts portal dialog (same popup as GNOME's built-in
      shortcut), keep the binding session alive, report inline status, and retain
      **Copy** for manual/Portal-less setups. The fallback recording binding routes
      portal Activated/Deactivated edges through the shared activation logic, so
      push-to-talk, hold-or-toggle, and toggle modes all work for it. Corrected
      version to **0.3.0**.
