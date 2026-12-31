"""Command-line interface and headless transcription."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import Sequence

from . import models
from .config import VERSION, Settings
from .recognizer import RecognizerEngine
from .single_instance import send_command


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tinytype",
        description="TinyType — offline voice typing for Linux (TinyASR and Sherpa ONNX).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {VERSION}",
    )
    parser.add_argument(
        "--toggle-transcription",
        action="store_true",
        help=(
            "Toggle recording on/off. Sent to the running instance if there is one, "
            "otherwise TinyType starts and begins recording. Use this as the command "
            "for your desktop's custom shortcut."
        ),
    )
    parser.add_argument(
        "--cancel",
        action="store_true",
        help="Cancel the current recording/transcription in the running instance; does nothing if not running.",
    )
    parser.add_argument(
        "--next-language",
        action="store_true",
        help=(
            "Cycle the selected model's language (Auto -> each supported language). "
            "Can be bound as a desktop shortcut on Wayland."
        ),
    )
    parser.add_argument(
        "--next-model",
        action="store_true",
        help=(
            "Cycle through installed models. "
            "Can be bound as a desktop shortcut on Wayland."
        ),
    )
    parser.add_argument(
        "--start-minimized",
        action="store_true",
        help="Start minimized in the system tray without creating the main window.",
    )
    parser.add_argument(
        "--start-hidden",
        action="store_true",
        help="Alias for --start-minimized (kept for compatibility).",
    )
    parser.add_argument("--no-tray", action="store_true", help="Disable the system tray icon.")
    parser.add_argument("--debug", action="store_true", help="Enable verbose debug logging.")
    parser.add_argument(
        "-f",
        "--transcribe-file",
        metavar="AUDIO",
        help="Transcribe an audio file headlessly and exit (no microphone, no pasting).",
    )
    parser.add_argument(
        "--model",
        metavar="MODEL",
        help="Model name or path to use with --transcribe-file / --list-models (default: selected model).",
    )
    parser.add_argument(
        "--list-models",
        action="store_true",
        help="List discovered models and exit. Honors --json.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit --transcribe-file / --list-models results as JSON.",
    )
    return parser


def _setup_logging(debug: bool) -> None:
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(
            level=logging.DEBUG if debug else logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
            stream=sys.stderr,
        )
    logging.getLogger("tinytype").setLevel(logging.DEBUG if debug else logging.INFO)


def _discover_models(settings: Settings) -> list[dict]:
    return models.load_models(
        settings.get("scan_dirs"),
        settings.get("imported_models"),
        settings.get("hidden_models"),
    )


def _resolve_model(settings: Settings, model_list: list[dict], query: str | None) -> dict:
    if query:
        q = query.strip()
        q_lower = q.lower()
        q_path = Path(q).expanduser()
        # Exact path match first.
        try:
            q_resolved = str(q_path.resolve())
        except OSError:
            q_resolved = str(q_path)
        for model in model_list:
            if model["path"] == q_resolved:
                return model
        exact = [m for m in model_list if q_lower in (m.get("display_name", "").lower(), m.get("name", "").lower())]
        if len(exact) == 1:
            return exact[0]
        partial = [
            m
            for m in model_list
            if q_lower in m.get("display_name", "").lower()
            or q_lower in m.get("name", "").lower()
            or q_lower in m.get("path", "").lower()
        ]
        if len(partial) == 1:
            return partial[0]
        if len(partial) > 1:
            names = ", ".join(m.get("display_name") or m.get("name") for m in partial)
            raise ValueError(f"Model '{query}' is ambiguous; matches: {names}")
        # Last chance: a path to a model that is not in the scan dirs.
        info = models.detect_model(q)
        if info is not None:
            return info
        raise ValueError(f"Model '{query}' not found. Use --list-models to see available models.")

    selected_path = settings.get("model_path")
    if selected_path:
        try:
            resolved = str(Path(selected_path).expanduser().resolve())
        except OSError:
            resolved = selected_path
        for model in model_list:
            if model["path"] == resolved:
                return model
        info = models.detect_model(selected_path)
        if info is not None:
            return info
        raise ValueError(
            f"Selected model is missing: {selected_path}. Choose another with --model (see --list-models)."
        )
    if len(model_list) == 1:
        return model_list[0]
    if not model_list:
        raise ValueError("No models found. Add models to a scan folder or set model_path in settings.")
    raise ValueError("No model selected. Pass --model (see --list-models) or select one in the GUI.")


def _cmd_list_models(args) -> int:
    settings = Settings()
    model_list = _discover_models(settings)
    selected_path = settings.get("model_path") or ""
    try:
        if selected_path:
            selected_path = str(Path(selected_path).expanduser().resolve())
    except OSError:
        pass

    if args.model:
        try:
            chosen = _resolve_model(settings, model_list, args.model)
            selected_path = chosen["path"]
        except ValueError as exc:
            print(f"tinytype: {exc}", file=sys.stderr)
            return 1

    if args.json:
        payload = [
            {
                "name": m.get("display_name") or m.get("name"),
                "kind": m["kind"],
                "type": m["type_label"],
                "path": m["path"],
                "size_bytes": m["size_bytes"],
                "size": m["size_label"],
                "selected": m["path"] == selected_path,
            }
            for m in model_list
        ]
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    if not model_list:
        scan_dirs = ", ".join(settings.get("scan_dirs") or []) or "(none)"
        print(f"No models found. Scan folders: {scan_dirs}")
        print("Put .tzf/.tzf.gz files or Sherpa ONNX model folders there, or import one in the GUI.")
        return 0
    for model in model_list:
        marker = "*" if model["path"] == selected_path else " "
        name = model.get("display_name") or model.get("name")
        print(f"{marker} {name:<42} {model['type_label']:<30} {model['size_label']:>9}  {model['path']}")
    return 0


def _cmd_transcribe_file(args) -> int:
    audio_path = Path(args.transcribe_file).expanduser()
    if not audio_path.is_file():
        print(f"tinytype: audio file not found: {audio_path}", file=sys.stderr)
        return 1
    settings = Settings()
    model_list = _discover_models(settings)
    try:
        model = _resolve_model(settings, model_list, args.model)
    except ValueError as exc:
        print(f"tinytype: {exc}", file=sys.stderr)
        return 1

    engine = RecognizerEngine()
    started = time.perf_counter()
    try:
        text = engine.transcribe(
            model,
            audio_path,
            language=str(settings.get("language") or ""),
            greedy=bool(settings.get("greedy")),
            threads=max(1, int(settings.get("threads") or 4)),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"tinytype: {exc}", file=sys.stderr)
        return 1
    elapsed = time.perf_counter() - started
    if args.json:
        print(
            json.dumps(
                {
                    "text": text,
                    "model": model.get("display_name") or model.get("name"),
                    "model_path": model["path"],
                    "audio": str(audio_path),
                    "elapsed_seconds": round(elapsed, 3),
                },
                ensure_ascii=False,
            )
        )
    else:
        print(text)
    return 0


def _cmd_gui(args) -> int:
    forward: list[str] = []
    if getattr(args, "toggle_transcription", False):
        forward.append("--toggle-transcription")
    if getattr(args, "cancel", False):
        forward.append("--cancel")
    if getattr(args, "next_language", False):
        forward.append("--next-language")
    if getattr(args, "next_model", False):
        forward.append("--next-model")

    if forward:
        if send_command(forward):
            return 0
        if args.cancel and not (
            args.toggle_transcription
            or getattr(args, "next_language", False)
            or getattr(args, "next_model", False)
        ):
            # Cancel with nothing running is a no-op.
            return 0
    elif getattr(args, "start_minimized", False) or getattr(args, "start_hidden", False):
        # Starting minimized must not raise an already-running instance's window.
        if send_command(["--start-minimized"]):
            return 0
    else:
        if send_command(["--show"]):
            return 0

    from .app import run_gui

    return run_gui(args)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    _setup_logging(args.debug)

    if args.list_models and args.transcribe_file:
        parser.error("--list-models and --transcribe-file cannot be used together")
    if args.list_models:
        return _cmd_list_models(args)
    if args.transcribe_file:
        return _cmd_transcribe_file(args)
    return _cmd_gui(args)


if __name__ == "__main__":
    raise SystemExit(main())
