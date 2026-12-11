"""Building the frontend and the Linux release binary on this computer."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

from .remote import Cancelled, q

IS_WINDOWS = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0


class BuildError(Exception):
    pass


def stream(
    command,
    on_line: Callable[[str], None],
    cancelled: Callable[[], bool],
    cwd: str | None = None,
    stdin_text: str | None = None,
    shell: bool = False,
) -> int:
    process = subprocess.Popen(
        command,
        cwd=cwd,
        shell=shell,
        stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=NO_WINDOW,
    )
    if stdin_text is not None and process.stdin:
        process.stdin.write(stdin_text.replace("\r\n", "\n").encode("utf-8"))
        process.stdin.close()
    assert process.stdout
    for raw in iter(process.stdout.readline, b""):
        line = raw.decode("utf-8", "replace").rstrip()
        # Strip terminal colour codes from cargo and vite.
        line = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line)
        if line:
            on_line(line)
        if cancelled():
            process.kill()
            raise Cancelled()
    return process.wait()


def list_wsl_distros() -> list[str]:
    if not IS_WINDOWS or not shutil.which("wsl.exe"):
        return []
    try:
        output = subprocess.run(
            ["wsl.exe", "-l", "-q"], capture_output=True, timeout=20, creationflags=NO_WINDOW
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    text = output.decode("utf-16-le", "ignore") if b"\x00" in output else output.decode("utf-8", "ignore")
    names = [line.strip().strip("\x00") for line in text.splitlines()]
    return [name for name in names if name and "docker-desktop" not in name.lower()]


def build_frontend(project: str, command: str, on_line, cancelled) -> None:
    on_line(f"$ {command}")
    code = stream(command, on_line, cancelled, cwd=project, shell=True)
    if code != 0:
        raise BuildError(f"The frontend build failed (exit {code}).")
    if not (Path(project) / "public" / "build" / "manifest.json").is_file():
        raise BuildError("The frontend build finished but public/build/manifest.json is missing.")


def build_rust(
    *,
    project: str,
    binary: str,
    slug: str,
    mode: str,
    distro: str,
    jobs: int,
    output: Path,
    on_line,
    cancelled,
) -> dict:
    """Build the release binary for Linux and copy it to `output`. Returns build machine facts."""
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()

    if mode == "native":
        if sys.platform != "linux":
            raise BuildError("Native builds only work on Linux. Choose WSL on Windows.")
        on_line(f"$ cargo build --release --locked -j {jobs}")
        code = stream(["cargo", "build", "--release", "--locked", "-j", str(jobs)], on_line, cancelled, cwd=project)
        if code != 0:
            raise BuildError(f"cargo build failed (exit {code}).")
        built = Path(project) / "target" / "release" / binary
        if not built.is_file():
            raise BuildError(f"The build did not produce target/release/{binary}.")
        shutil.copy2(built, output)
        glibc = subprocess.run(["ldd", "--version"], capture_output=True, text=True).stdout.splitlines()
        return {"glibc": _glibc(glibc[0] if glibc else "")}

    if not IS_WINDOWS:
        raise BuildError("WSL builds only work on Windows. Choose Native on Linux.")
    if not distro:
        raise BuildError("Choose a WSL distribution on the Project page.")

    # The script reaches WSL through stdin, so wsl.exe never re-parses `$` or quotes.
    script = f"""
set -eo pipefail
[ -f "$HOME/.cargo/env" ] && . "$HOME/.cargo/env"
export PATH="$HOME/.cargo/bin:$PATH"
command -v cargo >/dev/null || {{ echo "cargo is not installed in this WSL distribution. Install Rust with rustup first."; exit 3; }}
command -v cc >/dev/null || {{ echo "No C compiler in WSL. Run: sudo apt install build-essential"; exit 3; }}
SRC=$(wslpath -a {q(project)})
OUT=$(wslpath -a {q(str(output))})
DST="$HOME/.lokyfordeploy/builds/{slug}"
mkdir -p "$DST"
echo "Copying the project into WSL ($DST)"
find "$DST" -mindepth 1 -maxdepth 1 ! -name target -exec rm -rf {{}} +
tar -C "$SRC" --exclude=./target --exclude=./node_modules --exclude=./.git --exclude=./.env --exclude=./public/hot -cf - . | tar -C "$DST" -xf -
cd "$DST"
echo "BUILD_GLIBC=$(ldd --version | head -1)"
echo "$ cargo build --release --locked -j {int(jobs)}"
cargo build --release --locked -j {int(jobs)} 2>&1
test -x target/release/{q(binary)} || {{ echo "The build did not produce target/release/{binary}"; exit 4; }}
cp target/release/{q(binary)} "$OUT"
echo "Copied the binary to Windows."
"""
    facts = {"glibc": ""}

    def capture(line: str):
        if line.startswith("BUILD_GLIBC="):
            facts["glibc"] = _glibc(line)
            on_line(f"WSL glibc {facts['glibc']}")
        else:
            on_line(line)

    code = stream(["wsl.exe", "-d", distro, "-e", "bash", "-s"], capture, cancelled, stdin_text=script)
    if code != 0:
        raise BuildError(f"The WSL build failed (exit {code}).")
    if not output.is_file():
        raise BuildError("The binary was not copied back from WSL.")
    return facts


def _glibc(text: str) -> str:
    match = re.search(r"(\d+\.\d+)\s*$", text.strip())
    return match.group(1) if match else ""


def version_tuple(text: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in text.split("."))
    except ValueError:
        return ()
