"""PyInstaller entry point for TinyType.

Keeping a real top-level script avoids executing the package's ``__main__``
module with relative imports, which does not work when frozen.
"""

from tinytype.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
