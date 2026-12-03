"""Put services/sandbox on sys.path so tests import gate, egress and necro_sandbox."""

import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
