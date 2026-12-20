"""Capture the six Wave 2 118x36 real-terminal PNG screenshots for PR comments.

Drives the fixture-backed `tu` sessions from `tests.test_wave2_tui`, saves each
screen into `--out-dir`, and fails when a capture shows horizontal overflow
(the `▍` marker).
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.test_wave2_tui import open_wave2_session, run_command  # noqa: E402

if TYPE_CHECKING:
    from tests.test_wave2_tui import _Wave2TuSession


def _snap(tu_bin: str, session: _Wave2TuSession, out_dir: Path, filename: str) -> None:
    out_file = out_dir / filename
    subprocess.run(  # noqa: S603
        [
            tu_bin,
            "screenshot",
            "--name",
            session.name,
            "--png",
            "--no-cursor",
            "-o",
            str(out_file),
        ],
        check=True,
    )
    if "▍" in session.screenshot_text():
        raise RuntimeError(f"horizontal overflow detected in {filename}")
    print(f"captured {out_file} ({out_file.stat().st_size} bytes)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    raw_out_dir: object = args.out_dir
    if not isinstance(raw_out_dir, Path):
        raise TypeError("--out-dir must be a Path")
    out_dir = raw_out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    tu_bin = shutil.which("tu")
    if tu_bin is None:
        raise RuntimeError("terminal-use (tu) is not installed")

    with open_wave2_session() as session:
        run_command(session, ":nodes")
        session.wait_text("500m/4")
        _snap(tu_bin, session, out_dir, "wave2-nodes.png")

        session.press("Enter")
        session.wait_text("payments-api-1")
        _snap(tu_bin, session, out_dir, "wave2-node-pods.png")

        run_command(session, ":deploy")
        session.wait_text("storefront-web")
        session.press("Enter")
        session.wait_text(r"Pods \(deployment/storefront-web\)")
        session.wait_text("storefront-web-1")
        _snap(tu_bin, session, out_dir, "wave2-workloads-drilldown.png")

        run_command(session, ":ing")
        session.wait_text("shop.example.com")
        _snap(tu_bin, session, out_dir, "wave2-ingresses.png")

        run_command(session, ":rb")
        session.wait_text("read-pods-binding")
        _snap(tu_bin, session, out_dir, "wave2-rbac.png")

    with open_wave2_session() as session:
        run_command(session, ":cj")
        session.wait_text("nightly-backup")
        session.press("s")
        session.wait_text("Suspend cronjob/nightly-backup")
        session.press("y")
        session.wait_text("Suspended cronjob/nightly-backup")
        session.wait_text("yes")
        _snap(tu_bin, session, out_dir, "wave2-cronjobs.png")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
