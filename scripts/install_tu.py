"""Install the pinned terminal-use (`tu`) binary for real-terminal UI checks.

`tu` is a Rust CLI distributed as GitHub release binaries, not a Python
package, so it cannot live in `[dependency-groups] dev`. `make dev-tools`
runs this installer to place the pinned version, verified against its sha256,
in `~/.local/bin` (override with `--dest`).

    uv run python scripts/install_tu.py
    uv run python scripts/install_tu.py --dest /tmp/bin
"""

from __future__ import annotations

import argparse
import hashlib
import platform
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

TU_VERSION = "1.6.1"
RELEASE_URL = "https://github.com/flipbit03/terminal-use/releases/download/v{version}/{asset}"

# version -> platform key -> (release asset, sha256)
CHECKSUMS: dict[str, dict[str, tuple[str, str]]] = {
    "1.6.1": {
        "linux-x86_64": (
            "tu_linux_x86_64",
            "121dc2d3c41222a5361acfbb9ca6db4890ec31ae1dafeb72dd63e7f954b6dbe3",
        ),
        "linux-aarch64": (
            "tu_linux_aarch64",
            "686c285a267d1c5c95201f857eda6187ba08377a89e656af58ff5aef84194ae5",
        ),
        "darwin-arm64": (
            "tu_macos_aarch64",
            "4160c20a72ba99f9ad08c10d208be7efa9a743302c1acbad62981522680f99a4",
        ),
    },
}


def platform_key() -> str:
    """Map python's system/machine names onto the release asset naming."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    aliases = {"amd64": "x86_64", "arm64": "arm64"}
    return f"{system}-{aliases.get(machine, machine)}"


def installed_version(binary: Path) -> str | None:
    """Return the version reported by `tu --version`, or None if unavailable."""
    if not binary.exists():
        return None
    try:
        result = subprocess.run(  # noqa: S603
            [str(binary), "--version"], capture_output=True, text=True, check=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None
    parts = result.stdout.split()
    return parts[-1] if parts else None


def _fetch_verified(request: urllib.request.Request, expected_sha256: str, dest_dir: Path) -> Path:
    """Download into a temp file in dest_dir and verify its sha256."""
    digest = hashlib.sha256()
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=dest_dir, prefix=".tu-", delete=False) as handle:
            tmp_path = Path(handle.name)
            with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310
                while chunk := response.read(64 * 1024):
                    digest.update(chunk)
                    handle.write(chunk)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    if digest.hexdigest() != expected_sha256:
        tmp_path.unlink(missing_ok=True)
        raise RuntimeError(f"sha256 mismatch: expected {expected_sha256}, got {digest.hexdigest()}")
    return tmp_path


def download(asset: str, version: str, expected_sha256: str, dest_dir: Path) -> None:
    """Download one release binary, verify its checksum, and install it as `tu`."""
    url = RELEASE_URL.format(version=version, asset=asset)
    request = urllib.request.Request(  # noqa: S310
        url, headers={"User-Agent": "kuno-dev-tools"}
    )
    tmp_path: Path | None = None
    try:
        tmp_path = _fetch_verified(request, expected_sha256, dest_dir)
        tmp_path.chmod(0o755)
        tmp_path.replace(dest_dir / "tu")
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default=TU_VERSION, help="terminal-use release to install")
    parser.add_argument(
        "--dest", type=Path, default=Path.home() / ".local" / "bin", help="install directory"
    )
    args = parser.parse_args()

    binary = args.dest / "tu"
    if installed_version(binary) == args.version:
        print(f"tu {args.version} already installed at {binary}")
        return 0

    checksums = CHECKSUMS.get(args.version)
    if checksums is None:
        print(
            f"no pinned checksums for terminal-use {args.version}; "
            f"run `cargo install terminal-use --version {args.version} --locked`",
            file=sys.stderr,
        )
        return 1
    key = platform_key()
    entry = checksums.get(key)
    if entry is None:
        print(
            f"no prebuilt terminal-use binary for {key}; "
            f"run `cargo install terminal-use --version {args.version} --locked`",
            file=sys.stderr,
        )
        return 1

    args.dest.mkdir(parents=True, exist_ok=True)
    asset, sha256 = entry
    download(asset, args.version, sha256, args.dest)
    print(f"installed tu {args.version} at {binary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
