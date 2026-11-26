# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Mykhailo Zvir
from __future__ import annotations

import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOME = Path(os.environ.get("FACTKEEPER_HOME", HERE.parents[1]))
DEMO = Path(os.environ.get("FACTKEEPER_DEMO_DATA", HOME / "data" / "demo"))
EVALS = HOME / "evals"
