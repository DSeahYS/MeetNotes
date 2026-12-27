from __future__ import annotations

import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)


def _log_crash(exc_text: str) -> None:
    data_dir = PROJECT_ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    log_path = data_dir / "crash.log"
    stamp = datetime.now(timezone.utc).isoformat()
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(f"\n=== {stamp} ===\n{exc_text}\n")


if __name__ == "__main__":
    try:
        from app.desktop import main

        main()
    except Exception:
        _log_crash(traceback.format_exc())
        raise
