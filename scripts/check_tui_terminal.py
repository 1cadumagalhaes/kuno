"""Run the real kuno CLI under terminal-use (`tu`) against a fake Kubernetes API.

This is the real-terminal counterpart to `capture_site_screenshots.py`: it
exercises the actual CLI, kubeconfig loader, HTTP client and rendering inside a
headless terminal, asserts the pods screen rendered, and can save a PNG.

    uv run python scripts/check_tui_terminal.py
    uv run python scripts/check_tui_terminal.py --png /tmp/kuno-tu.png --theme nord
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    from tests.tu_harness import (
        EXPECTED_TEXT,
        PODS,
        SIZE,
        FakeKubeCluster,
        TuSession,
        find_tu,
        isolated_env,
    )

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--png", type=Path, help="write a PNG screenshot of the pods screen")
    parser.add_argument("--theme", help="ui.theme to write into the isolated config")
    parser.add_argument("--size", default=SIZE)
    args = parser.parse_args()

    if find_tu() is None:
        print("tu not found; run `make dev-tools` first", file=sys.stderr)
        return 1

    with (
        FakeKubeCluster() as cluster,
        isolated_env(cluster.port, theme=args.theme) as env,
        TuSession(env=env, size=args.size) as session,
    ):
        content = session.wait_text("storefront-7d9f", timeout_ms=25000)
        missing = [needle for needle in EXPECTED_TEXT if needle not in content]
        if missing:
            print("screen missing expected text: " + ", ".join(missing), file=sys.stderr)
            print(content, file=sys.stderr)
            return 1
        if args.png is not None:
            session.screenshot_png(args.png)
            print(f"wrote {args.png}")
        print(f"tui check ok ({args.size}): {len(PODS)} pods rendered under tu")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
