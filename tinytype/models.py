"""Discovery and metadata for local ASR models.

Models stay where they are on disk; TinyType only records path references.
Supported layouts (same as Local-ASR):

  * Sherpa ONNX Zipformer transducer directory:
        encoder*.onnx + decoder*.onnx + joiner*.onnx + tokens.txt
    Encoder metadata distinguishes streaming (OnlineRecognizer) models from
    offline (OfflineRecognizer) ones.
  * Sherpa ONNX Whisper directory:
        *encoder*.onnx + *decoder*.onnx + *tokens*.txt
  * TinyASR model file (.tzf or .tzf.gz), or a directory containing one.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

TYPE_LABELS = {
    "sherpa_offline": "Sherpa Zipformer (offline)",
    "sherpa_streaming": "Sherpa Zipformer (streaming)",
    "whisper": "Whisper (Sherpa ONNX)",
    "tinyasr": "TinyASR",
}

WHISPER_LANGUAGES = (
    "af", "am", "ar", "as", "az", "ba", "be", "bg", "bn", "bo", "br", "bs",
    "ca", "cs", "cy", "da", "de", "el", "en", "es", "et", "eu", "fa", "fi",
    "fo", "fr", "gl", "gu", "ha", "haw", "he", "hi", "hr", "ht", "hu", "hy",
    "id", "is", "it", "ja", "jw", "ka", "kk", "km", "kn", "ko", "la", "lb",
    "ln", "lo", "lt", "lv", "mg", "mi", "mk", "ml", "mn", "mr", "ms", "mt",
    "my", "ne", "nl", "nn", "no", "oc", "pa", "pl", "ps", "pt", "ro", "ru",
    "sa", "sd", "si", "sk", "sl", "sn", "so", "sq", "sr", "su", "sv", "sw",
    "ta", "te", "tg", "th", "tk", "tl", "tr", "tt", "uk", "ur", "uz", "vi",
    "yi", "yo", "yue", "zh",
)

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
BUNDLED_VAD = ASSETS_DIR / "silero_vad.onnx"

_LANGUAGE_CACHE: dict[tuple, tuple[str, ...]] = {}


def _nonempty_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _resolve(path: str | Path) -> Path:
    p = Path(path).expanduser()
    try:
        return p.resolve()
    except OSError:
        return p.absolute()


def format_size(num_bytes: int) -> str:
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{num_bytes} B"


def path_size_bytes(path: Path) -> int:
    try:
        if path.is_file():
            return path.stat().st_size
        total = 0
        for child in path.rglob("*"):
            if child.is_file():
                try:
                    total += child.stat().st_size
                except OSError:
                    pass
        return total
    except OSError:
        return 0


def find_sherpa_files(model_dir: str | Path) -> tuple[Path, Path, Path, Path] | None:
    """Return (encoder, decoder, joiner, tokens) for a transducer model directory."""
    model_dir = Path(model_dir)
    tokens = model_dir / "tokens.txt"
    if not _nonempty_file(tokens):
        return None

    def pick(pattern: str, exact: str) -> Path | None:
        files = sorted(p for p in model_dir.glob(pattern) if _nonempty_file(p))
        if not files:
            return None
        for candidate in files:
            if candidate.name == exact:
                return candidate
        return files[0]

    encoder = pick("encoder*.onnx", "encoder.onnx")
    decoder = pick("decoder*.onnx", "decoder.onnx")
    joiner = pick("joiner*.onnx", "joiner.onnx")
    if encoder is None or decoder is None or joiner is None:
        return None
    return encoder, decoder, joiner, tokens


def find_whisper_files(model_dir: str | Path) -> tuple[Path, Path, Path] | None:
    """Return (encoder, decoder, tokens) for a Sherpa ONNX Whisper directory."""
    model_dir = Path(model_dir)
    if any(_nonempty_file(p) for p in model_dir.glob("joiner*.onnx")):
        return None

    def pick(patterns: tuple[str, ...]) -> Path | None:
        for pattern in patterns:
            files = sorted(p for p in model_dir.glob(pattern) if _nonempty_file(p))
            if files:
                return files[0]
        return None

    encoder = pick(("*encoder*.onnx", "encoder*.onnx"))
    decoder = pick(("*decoder*.onnx", "decoder*.onnx"))
    tokens = pick(("*tokens*.txt", "tokens.txt"))
    if encoder is None or decoder is None or tokens is None:
        return None
    # A Zipformer/transducer directory whose joiner is missing must not be
    # misdetected as Whisper: genuine Sherpa Whisper exports prefix the files
    # (e.g. tiny-encoder.onnx / tiny-tokens.txt), whereas transducer dirs use
    # the bare encoder.onnx / decoder.onnx / tokens.txt names.
    if (encoder.name, decoder.name, tokens.name) == ("encoder.onnx", "decoder.onnx", "tokens.txt"):
        return None
    return encoder, decoder, tokens


def whisper_is_english_only(model_dir: str | Path, encoder: str | Path | None = None) -> bool:
    names = [Path(model_dir).name]
    if encoder is not None:
        names.append(Path(encoder).name)
    return any(re.search(r"(?:^|[._-])en(?:[._-]|$)", name.lower()) for name in names)


def _is_streaming_sherpa(model_dir: Path, encoder: Path) -> bool:
    # ONNX metadata sits at the end of the encoder file:
    # "streaming zipformer2" vs "non-streaming zipformer2".
    try:
        with encoder.open("rb") as fh:
            fh.seek(max(0, encoder.stat().st_size - 8192))
            tail = fh.read()
        if b"non-streaming" in tail:
            return False
        if b"streaming zipformer" in tail:
            return True
    except OSError:
        pass
    name = model_dir.name.lower()
    return "streaming" in name and "non-streaming" not in name


def _find_tinyasr_file(path: Path) -> Path | None:
    if path.is_file():
        if path.name.lower().endswith((".tzf", ".tzf.gz")) and _nonempty_file(path):
            return path
        return None
    if path.is_dir():
        files = sorted(
            (
                p
                for p in path.iterdir()
                if _nonempty_file(p) and p.name.lower().endswith((".tzf", ".tzf.gz"))
            ),
            key=lambda p: p.name.lower(),
        )
        if files:
            return files[0]
    return None


def find_vad(model_path: str | Path = "", extra_dirs: tuple[str | Path, ...] = ()) -> str:
    """Locate Silero VAD next to the model, in extra dirs, or bundled with TinyType."""
    search_dirs: list[Path] = []
    if model_path:
        p = Path(model_path)
        search_dirs.append(p if p.is_dir() else p.parent)
    search_dirs.extend(Path(d) for d in extra_dirs)
    search_dirs.append(ASSETS_DIR)
    # Legacy Local-ASR work folder, in case the bundled asset is ever removed.
    search_dirs.append(Path.home() / "devel" / "Local-ASR" / "tinyasr_work")
    for directory in search_dirs:
        for name in ("silero_vad.onnx", "silero_vad.onnx.gz"):
            candidate = directory / name
            if _nonempty_file(candidate):
                return str(candidate)
    return ""


def _model_info(path: Path, kind: str, vad: str = "") -> dict:
    size = path_size_bytes(path)
    return {
        "name": path.name,
        "display_name": path.name,
        "kind": kind,
        "type_label": TYPE_LABELS[kind],
        "path": str(path),
        "vad": vad,
        "size_bytes": size,
        "size_label": format_size(size),
    }


def detect_model(path: str | Path) -> dict | None:
    p = _resolve(path)
    if not p.exists():
        return None

    if p.is_file():
        tiny = _find_tinyasr_file(p)
        if tiny is None:
            return None
        return _model_info(tiny, "tinyasr", find_vad(tiny))

    files = find_sherpa_files(p)
    if files is not None:
        kind = "sherpa_streaming" if _is_streaming_sherpa(p, files[0]) else "sherpa_offline"
        return _model_info(p, kind)

    if find_whisper_files(p) is not None:
        return _model_info(p, "whisper")

    tiny = _find_tinyasr_file(p)
    if tiny is not None:
        return _model_info(tiny, "tinyasr", find_vad(tiny))
    return None


def iter_models_in(path: str | Path) -> list[dict]:
    """Find a model at path, plus supported models one level down if it is a container folder."""
    p = _resolve(path)
    if not p.exists():
        return []
    if p.is_file():
        model = detect_model(p)
        return [model] if model is not None else []

    direct = detect_model(p)
    if direct is not None and (direct["kind"].startswith("sherpa") or direct["kind"] == "whisper"):
        return [direct]

    found: list[dict] = []
    if direct is not None:
        found.append(direct)
    for child in sorted(p.iterdir(), key=lambda c: c.name.lower()):
        if child.is_dir() or child.name.lower().endswith((".tzf", ".tzf.gz")):
            model = detect_model(child)
            if model is not None:
                found.append(model)

    deduped: list[dict] = []
    seen: set[str] = set()
    for model in found:
        if model["path"] not in seen:
            seen.add(model["path"])
            deduped.append(model)
    return deduped


def load_models(
    scan_dirs: list[str] | tuple[str, ...] = (),
    imported: list[str] | tuple[str, ...] = (),
    hidden: list[str] | tuple[str, ...] = (),
) -> list[dict]:
    """Return auto-discovered models under scan_dirs plus explicitly imported paths."""
    hidden_set = {str(_resolve(p)) for p in hidden}
    ordered: list[dict] = []
    seen: set[str] = set()
    for source in [*scan_dirs, *imported]:
        if not str(source).strip():
            continue
        for model in iter_models_in(source):
            key = model["path"]
            if key in seen or key in hidden_set:
                continue
            seen.add(key)
            ordered.append(model)

    ordered.sort(key=lambda m: m["name"].lower())
    name_counts = Counter(m["name"] for m in ordered)
    for model in ordered:
        if name_counts[model["name"]] > 1:
            model["display_name"] = f"{model['name']} [{Path(model['path']).parent.name}]"
        else:
            model["display_name"] = model["name"]
    return ordered


def supported_languages(model: dict) -> tuple[str, ...] | None:
    """Language codes the model accepts, or None when it has no language choice."""
    kind = model.get("kind")
    if kind == "whisper":
        files = find_whisper_files(model["path"])
        encoder = files[0] if files else None
        if whisper_is_english_only(model["path"], encoder):
            return ("en",)
        return WHISPER_LANGUAGES
    if kind != "tinyasr":
        return None

    path = Path(model["path"])
    try:
        st = path.stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
    except OSError:
        return ()
    cached = _LANGUAGE_CACHE.get(key)
    if cached is not None:
        return cached

    languages: tuple[str, ...] = ()
    vad = model.get("vad") or find_vad(path)
    if vad:
        try:
            from tinyasr import Model

            tiny = Model(path, vad=vad, offline=True, threads=1)
            languages = tuple(tiny.languages)
            del tiny
        except Exception:  # noqa: BLE001 - language list is best-effort
            languages = ()
    _LANGUAGE_CACHE[key] = languages
    return languages
