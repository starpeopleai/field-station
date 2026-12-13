"""Optional tracker accelerators for the invoking macOS CPython interpreter."""
import platform
import subprocess
import sys
import sysconfig
import tempfile
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path


def build():
    arch = platform.machine()
    if (sys.platform != "darwin" or sys.implementation.name != "cpython"
            or arch not in ("arm64", "x86_64") or sysconfig.get_config_var("Py_GIL_DISABLED")):
        raise SystemExit("Use standard macOS CPython on arm64 or x86_64")
    root = Path(__file__).resolve().parent
    flags = ["clang", "-arch", arch, "-O3", "-Wall", "-Werror", "-ffp-contract=off"]
    builds = [
        ("track_sweep.c", "track_sweep.dylib", ["-dynamiclib"]),
        ("track_two.c", "track_two.dylib", ["-dynamiclib"]),
        ("direct_rows.c", "_direct_rows" + EXTENSION_SUFFIXES[0],
         ["-bundle", "-undefined", "dynamic_lookup", "-I" + sysconfig.get_path("include")]),
    ]
    with tempfile.TemporaryDirectory(dir=root) as temp:
        for src, out, options in builds:
            subprocess.run([*flags, *options, src, "-o", str(Path(temp) / out)],
                           cwd=root, check=True)
        for _, out, _ in builds:
            (Path(temp) / out).replace(root / out)
            print(arch, out)


if __name__ == "__main__":
    build()
