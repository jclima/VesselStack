#!/usr/bin/env python3
"""Entry point of vesselstack-agent-write.service.  The work is in aw_server.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aw_server  # noqa: E402

if __name__ == "__main__":
    sys.exit(aw_server.main())
