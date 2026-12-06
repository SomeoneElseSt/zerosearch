"""Load the image's compiled gsplat extension before using the upstream JIT."""

from importlib.util import find_spec
from pathlib import Path
import sys


LOAD_EXTENSION_DOCSTRING = '    """Load a JIT compiled extension."""\n'
LOAD_PREBUILT = """    if build_directory and os.path.isfile(os.path.join(build_directory, f"{name}.so")):
        try:
            return _import_module_from_library(name, build_directory, True)
        except (ImportError, OSError):
            pass  # Missing symbols or an incompatible build should still go through JIT.
"""


def main() -> int:
    package = find_spec("gsplat")
    if package is None or package.origin is None:
        print("Could not find the installed gsplat package", file=sys.stderr)
        return 1
    backend = Path(package.origin).parent / "cuda" / "_backend.py"
    source = backend.read_text()
    if LOAD_PREBUILT in source:
        return 0
    if source.count(LOAD_EXTENSION_DOCSTRING) != 1:
        print(f"Unexpected gsplat backend layout: {backend}", file=sys.stderr)
        return 1
    backend.write_text(source.replace(
        LOAD_EXTENSION_DOCSTRING, LOAD_EXTENSION_DOCSTRING + LOAD_PREBUILT, 1,
    ))
    return 0


if __name__ == "__main__":
    sys.exit(main())
