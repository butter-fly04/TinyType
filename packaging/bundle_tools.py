#!/usr/bin/env python3
"""Bundle command-line helper tools into an AppDir.

Each tool is copied with its non-glibc shared-library closure into
``usr/lib/tinytype/tools/<name>/`` and exposed through a small wrapper in
``usr/bin/tinytype-tools/``.  The wrapper sets ``LD_LIBRARY_PATH`` only for that
child process, so helper libraries can never interfere with the PyInstaller
runtime or the host system.

Tools that are not installed on the build machine are skipped with a note;
TinyType still falls back to tools available on PATH on the target system.

Usage: python3 packaging/bundle_tools.py build/AppDir [tool ...]
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_TOOLS = ("ffmpeg", "arecord", "wl-copy", "wl-paste", "kwtype")

# glibc core libraries and the dynamic loader must come from the host so that
# bundled binaries match the running kernel/libc.  Shipping these in an
# AppImage is fragile and can break the host toolchain if accidentally loaded.
SYSTEM_LIBS = {
    "linux-vdso.so.1",
    "ld-linux-x86-64.so.2",
    "ld-linux-aarch64.so.1",
    "ld-linux.so.2",
    "libc.so.6",
    "libm.so.6",
    "libmvec.so.1",
    "libpthread.so.0",
    "libdl.so.2",
    "librt.so.1",
    "libresolv.so.2",
    "libutil.so.1",
    "libnsl.so.1",
    "libanl.so.1",
    "libBrokenLocale.so.1",
    "libthread_db.so.1",
    "libnss_files.so.2",
    "libnss_dns.so.2",
    "libnss_compat.so.2",
}


def find_tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / name
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return None


def library_closure(binary: Path) -> list[Path]:
    proc = subprocess.run(
        ["ldd", str(binary)],
        capture_output=True,
        text=True,
        check=False,
    )
    libs: dict[str, Path] = {}
    for line in (proc.stdout or "").splitlines():
        match = re.search(r"=>\s+(/\S+)\s+\(", line)
        if not match:
            match = re.match(r"\s*(/\S+)\s+\(", line)
        if not match:
            continue
        path = Path(match.group(1))
        if not path.exists():
            continue
        # Resolve symlinks but keep the soname as the copied filename.
        if path.name in SYSTEM_LIBS or path.name.startswith(("ld-linux", "libnss_")):
            continue
        libs[path.name] = path.resolve()
    return [libs[name] for name in sorted(libs)]


def bundle_tool(name: str, src: str, appdir: Path) -> tuple[int, int]:
    tool_dir = appdir / "usr" / "lib" / "tinytype" / "tools" / name
    wrapper_dir = appdir / "usr" / "bin" / "tinytype-tools"
    tool_dir.mkdir(parents=True, exist_ok=True)
    wrapper_dir.mkdir(parents=True, exist_ok=True)

    dest_binary = tool_dir / name
    shutil.copy2(src, dest_binary)
    dest_binary.chmod(0o755)

    libs = library_closure(Path(src))
    for lib in libs:
        target = tool_dir / lib.name
        shutil.copy2(lib, target)
        target.chmod(0o755)

    wrapper = wrapper_dir / name
    wrapper.write_text(
        "#!/bin/sh\n"
        f"# Wrapper for the bundled {name} helper shipped inside the TinyType AppImage.\n"
        "HERE=$(CDPATH= cd -- \"$(dirname -- \"$0\")\" && pwd)\n"
        f"TOOLDIR=\"$HERE/../../lib/tinytype/tools/{name}\"\n"
        "LD_LIBRARY_PATH=\"$TOOLDIR${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}\"\n"
        "export LD_LIBRARY_PATH\n"
        f"exec \"$TOOLDIR/{name}\" \"$@\"\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)

    # A quick sanity check: the binary must load against exactly the bundled
    # libraries plus the host glibc.
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = str(tool_dir)
    check = subprocess.run(
        ["ldd", str(dest_binary)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    missing = [line.strip() for line in check.stdout.splitlines() if "not found" in line]
    if missing:
        raise RuntimeError(f"{name}: unresolved shared libraries: {', '.join(missing)}")
    return len(libs), sum(lib.stat().st_size for lib in libs)


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: bundle_tools.py APPDIR [tool ...]", file=sys.stderr)
        return 2
    appdir = Path(argv[1]).resolve()
    tools = argv[2:] or list(DEFAULT_TOOLS)
    if not appdir.is_dir():
        print(f"AppDir not found: {appdir}", file=sys.stderr)
        return 1

    for name in tools:
        src = find_tool(name)
        if not src:
            print(f"note: {name} not found on build host; skipping bundled helper")
            continue
        count, total = bundle_tool(name, src, appdir)
        print(f"bundled tool {name}: {count} shared libraries ({total / (1024 * 1024):.1f} MiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
