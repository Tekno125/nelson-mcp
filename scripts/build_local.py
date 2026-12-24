# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

#!/usr/bin/env python3
"""Build build/nelson.oxt without Docker, mirroring ``make build``.

The Docker dev image only supplies tools the host may lack: pyyaml and
markdown (pip packages), ImageMagick (icons) and LibreOffice SDK's
unoidl-write (.rdb). This script bootstraps the pip packages into
build/build-tools/ (kept out of the bundle), runs the same generation
scripts in the same order as the Makefile targets (vendor, manifest,
icons, rdb, sqlite3, docs), assembles with build_oxt.py --check, and
then verifies the .oxt carries every entry a Docker build would.

Nothing stale is shipped silently: if icon.svg is newer than the PNGs
and no rasterizer (magick, inkscape, rsvg-convert) is available, or the
IDL changed and unoidl-write cannot be found, the build stops with
the remedy instead of reusing old assets.

Usage:
    python scripts/build_local.py [--compare OTHER.oxt]

--compare diffs the result against another .oxt by entry list and
per-file hash, ignoring plugin/_build_id.py (it embeds the build
timestamp, so two correct builds never match byte for byte).
"""

import argparse
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_TOOLS = os.path.join(ROOT, "build", "build-tools")
OUTPUT = os.path.join("build", "nelson.oxt")

ICON_SPECS = [(16, "icon_16.png"), (24, "icon_24.png"), (42, "logo.png")]
REQUIRED_ENTRIES = [
    "registration/license.txt",
    "registration/license-apache.txt",
    "META-INF/manifest.xml",
    "plugin/_manifest.py",
    "plugin/lib/pysqlite3/_sqlite3.cp312-win_amd64.pyd",
    "XPromptFunction.rdb",
    "description.xml",
]


class BuildError(RuntimeError):
    pass


def log(message):
    print("build-local: %s" % message, flush=True)


def run(cmd, env=None, what="step"):
    log("%s: %s" % (what, " ".join(cmd)))
    proc = subprocess.run(cmd, cwd=ROOT, env=env)
    if proc.returncode != 0:
        raise BuildError("%s failed (exit %d): %s"
                         % (what, proc.returncode, " ".join(cmd)))


def _env_with_build_tools():
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = BUILD_TOOLS + (os.pathsep + existing if existing else "")
    return env


def _pip_available():
    proc = subprocess.run([sys.executable, "-m", "pip", "--version"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return proc.returncode == 0


def _pip_install(target, requirements):
    if not _pip_available():
        log("pip not available for %s; bootstrapping with ensurepip"
            % sys.executable)
        run([sys.executable, "-m", "ensurepip", "--default-pip"],
            what="ensurepip")
    if not _pip_available():
        raise BuildError(
            "pip is unavailable for %s and ensurepip did not provide it. "
            "Re-run with a Python that has pip, e.g. a fresh venv." % sys.executable)
    run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
         "--no-warn-script-location", "--target", target] + requirements,
        what="pip install")


def bootstrap_build_tools():
    """pyyaml + markdown into build/build-tools/, like the dev image."""
    needed = [os.path.join(BUILD_TOOLS, name)
              for name in ("yaml", "markdown")]
    if all(os.path.isdir(p) for p in needed):
        log("build-tools already present in build/build-tools/")
        return
    if os.path.isdir(BUILD_TOOLS):
        shutil.rmtree(BUILD_TOOLS)
    _pip_install(BUILD_TOOLS, ["pyyaml", "markdown"])


def vendor():
    """Fresh vendor install every run (no stale packages)."""
    vendor_dir = os.path.join(ROOT, "vendor")
    if os.path.isdir(vendor_dir):
        shutil.rmtree(vendor_dir)
    _pip_install(vendor_dir,
                 ["-r", os.path.join(ROOT, "requirements-vendor.txt")])
    with open(os.path.join(vendor_dir, ".installed"), "w"):
        pass


def _rasterize(svg, out, size):
    """Render one icon; return the tool used, or None if none exists."""
    magick = shutil.which("magick")
    if magick:
        run([magick, "-background", "none", "-density", "256", svg,
             "-resize", "%dx%d" % (size, size), out], what="icons (magick)")
        return "magick"
    inkscape = shutil.which("inkscape")
    if inkscape:
        run([inkscape, svg, "--export-type=png",
             "--export-filename=" + out, "-w", str(size), "-h", str(size)],
            what="icons (inkscape)")
        return "inkscape"
    rsvg = shutil.which("rsvg-convert")
    if rsvg:
        run([rsvg, "-w", str(size), "-h", str(size), "-o", out, svg],
            what="icons (rsvg-convert)")
        return "rsvg-convert"
    return None


def icons():
    svg = os.path.join(ROOT, "extension", "assets", "icon.svg")
    out_dir = os.path.join(ROOT, "build", "generated", "assets")
    os.makedirs(out_dir, exist_ok=True)
    tool = None
    for size, name in ICON_SPECS:
        out = os.path.join(out_dir, name)
        used = _rasterize(svg, out, size)
        if used is None:
            fresh = os.path.isfile(out) and os.path.getmtime(out) >= os.path.getmtime(svg)
            if fresh:
                log("icons: reusing %s (newer than icon.svg; no rasterizer found)"
                    % name)
                continue
            raise BuildError(
                "icons: %s is missing or older than extension/assets/icon.svg "
                "and no rasterizer (magick, inkscape, rsvg-convert) is on "
                "PATH. Install ImageMagick (or Inkscape) and re-run; the "
                "stale PNG is not shipped silently." % name)
        tool = used
    if tool:
        log("icons: rendered with %s" % tool)


def _find_unoidl():
    """(unoidl-write, LO program dir) from env, PATH, or known installs."""
    program_dirs = []
    env_program = os.environ.get("LO_PROGRAM_DIR")
    if env_program:
        program_dirs.append(env_program)
    if os.name == "nt":
        program_dirs += [
            r"C:\Program Files\LibreOffice\program",
            r"D:\Program Files\LibreOffice\program",
        ]
    else:
        program_dirs += ["/usr/lib64/libreoffice/program",
                         "/usr/lib/libreoffice/program"]
    candidates = []
    named = os.environ.get("UNOIDL_WRITE") or shutil.which("unoidl-write")
    if named:
        candidates.append(named)
    for program in program_dirs:
        candidates.append(os.path.join(program, "unoidl-write"))
        candidates.append(os.path.join(program, "unoidl-write.exe"))
        candidates.append(os.path.join(
            os.path.dirname(program), "sdk", "bin", "unoidl-write"))
        candidates.append(os.path.join(
            os.path.dirname(program), "sdk", "bin", "unoidl-write.exe"))
    for path in candidates:
        if path and os.path.isfile(path):
            for program in program_dirs + [os.path.dirname(path)]:
                if os.path.isfile(os.path.join(program, "types.rdb")):
                    return path, program
            return path, None
    return None, None


def _idl_unmodified():
    """True/False when git can tell, else None.

    A fresh checkout writes the .idl after the checked-in .rdb, so mtime
    alone would call unchanged IDL "changed" (CI works around the same
    thing by touching the .rdb); content is the honest signal.
    """
    git = shutil.which("git")
    if not git:
        return None
    proc = subprocess.run(
        [git, "-C", ROOT, "diff", "--quiet", "HEAD", "--",
         "idl/XPromptFunction.idl"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if proc.returncode == 0:
        return True
    if proc.returncode == 1:
        return False
    return None


def rdb():
    idl = os.path.join(ROOT, "idl", "XPromptFunction.idl")
    target = os.path.join(ROOT, "extension", "XPromptFunction.rdb")
    fresh = os.path.isfile(target) and os.path.getmtime(target) >= os.path.getmtime(idl)
    if fresh or (os.path.isfile(target) and _idl_unmodified()):
        log("rdb: reusing extension/XPromptFunction.rdb (IDL unchanged)")
        return
    tool, program = _find_unoidl()
    if not tool or not program:
        raise BuildError(
            "rdb: idl/XPromptFunction.idl changed but unoidl-write (the "
            "LibreOffice SDK) was not found. Install the LibreOffice SDK "
            "or set UNOIDL_WRITE / LO_PROGRAM_DIR; the checked-in .rdb "
            "is not silently reused for changed IDL.")
    run([tool,
         os.path.join(program, "types.rdb"),
         os.path.join(program, "types", "offapi.rdb"),
         idl, target], what="rdb (unoidl-write)")


def png_dimensions(data):
    """(width, height) of a PNG's IHDR, or None if it is not a PNG."""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def verify_oxt(path):
    """Problems with a built .oxt, empty list when it is complete."""
    problems = []
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        for entry in REQUIRED_ENTRIES:
            if entry not in names:
                problems.append("missing entry %s" % entry)
        if not any(n.startswith("plugin/lib/snowballstemmer/") for n in names):
            problems.append("missing vendored snowballstemmer")
        help_pages = [n for n in names
                      if n.startswith("help/") and n.endswith(".html")]
        if "help/index.html" not in names or len(help_pages) < 10:
            problems.append(
                "help/html incomplete (%d pages); is 'markdown' available "
                "to generate_help.py --html?" % len(help_pages))
        if not any(n.startswith("dialogs/") for n in names):
            problems.append("missing generated dialogs")
        for size, name in ICON_SPECS:
            entry = "assets/" + name
            if entry not in names:
                problems.append("missing icon %s" % entry)
            elif png_dimensions(zf.read(entry)) != (size, size):
                problems.append("icon %s is not %dx%d" % (entry, size, size))
    return problems


def compare_oxts(path_a, path_b):
    """Entry/content differences between two .oxt files (sans build id)."""
    def entries(path):
        with zipfile.ZipFile(path) as zf:
            return {n: hashlib.sha256(zf.read(n)).hexdigest()
                    for n in zf.namelist()
                    if n != "plugin/_build_id.py"}
    a, b = entries(path_a), entries(path_b)
    diffs = []
    for name in sorted(set(a) | set(b)):
        if name not in a:
            diffs.append("only in %s: %s" % (os.path.basename(path_b), name))
        elif name not in b:
            diffs.append("only in %s: %s" % (os.path.basename(path_a), name))
        elif a[name] != b[name]:
            diffs.append("content differs: %s" % name)
    return diffs


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--compare", metavar="OTHER.oxt",
                        help="fail if the result differs from OTHER.oxt "
                             "(per-entry content, except _build_id.py)")
    args = parser.parse_args(argv)
    try:
        env = _env_with_build_tools()
        bootstrap_build_tools()
        vendor()
        run([sys.executable, "scripts/generate_manifest.py"],
            env=env, what="manifest")
        icons()
        rdb()
        run([sys.executable, "scripts/fetch_sqlite3.py",
             "--python-version", "3.12"], what="sqlite3 payload")
        run([sys.executable, "scripts/generate_help.py", "--html"],
            env=env, what="docs")
        run([sys.executable, "scripts/build_oxt.py",
             "--output", OUTPUT, "--check"], what="assemble .oxt")
    except BuildError as exc:
        print("build-local: ERROR: %s" % exc, file=sys.stderr)
        return 1

    problems = verify_oxt(os.path.join(ROOT, OUTPUT))
    if problems:
        for problem in problems:
            print("build-local: ERROR: %s" % problem, file=sys.stderr)
        return 1
    log("verified %s" % OUTPUT)

    if args.compare:
        diffs = compare_oxts(os.path.join(ROOT, OUTPUT), args.compare)
        if diffs:
            for diff in diffs[:50]:
                print("build-local: DIFF: %s" % diff, file=sys.stderr)
            print("build-local: ERROR: %d difference(s) vs %s"
                  % (len(diffs), args.compare), file=sys.stderr)
            return 1
        log("identical to %s (except _build_id.py)" % args.compare)
    return 0


if __name__ == "__main__":
    sys.exit(main())
