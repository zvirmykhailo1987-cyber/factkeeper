# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
"""Run the whole test suite with coverage and write docs/test-results.json, so that the numbers in the README have a source.

python scripts/test_report.py
"""

from __future__ import annotations

import datetime as dt
import json
import platform
import subprocess  # nosec B404 - runs this repo's own test suite only
import sys
import tempfile
import xml.etree.ElementTree as ET  # nosec B405 - reads the file pytest has just written
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        xml, cov = Path(tmp) / "junit.xml", Path(tmp) / "coverage.json"
        done = subprocess.run(  # nosec B603
            [sys.executable, "-m", "pytest", "-q", "--cov", f"--cov-report=json:{cov}", f"--junitxml={xml}"],
            cwd=ROOT,
            check=False,
        )
        if done.returncode:
            raise SystemExit("the tests did not pass, nothing written")
        suite = ET.parse(xml).getroot()[0].attrib  # nosec B314
        totals = json.loads(cov.read_text(encoding="utf-8"))["totals"]
    out = {
        "measured": dt.date.today().isoformat(),
        "python": platform.python_version(),
        "system": platform.system(),
        "tests": int(suite["tests"]),
        "failed": int(suite["failures"]) + int(suite["errors"]),
        "skipped": int(suite["skipped"]),
        "seconds": round(float(suite["time"])),
        "branch_coverage_percent": round(totals["percent_covered"], 1),
    }
    (ROOT / "docs" / "test-results.json").write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(out))


if __name__ == "__main__":
    main()
