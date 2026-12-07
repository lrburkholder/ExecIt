"""Bounded child used to probe whether SDK shutdown reaches descendants."""
from pathlib import Path
import sys
import time

directory = Path(sys.argv[1])
(directory / "ready").touch()
deadline = time.monotonic() + 20
while not (directory / "release").exists() and time.monotonic() < deadline:
    time.sleep(0.05)
if (directory / "release").exists():
    (directory / "done").write_text("released")
