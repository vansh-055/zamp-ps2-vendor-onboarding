"""Test-only: run the real app with the fake reader, to look at the screens without the AI.

Usage:  python tests/run_fake_server.py <folder for data> <port> [seconds per document]
"""

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]

os.environ["ZAMPA_DB"] = str(Path(sys.argv[1]) / "app.db")
os.environ["PORT"] = sys.argv[2]
DELAY = float(sys.argv[3]) if len(sys.argv) > 3 else 0

import web_helpers  # noqa: E402
from app import reader, web, writer  # noqa: E402


def read(path, declared_type):
    time.sleep(DELAY)  # only so that progress can be seen on screen
    return web_helpers.fake_read(path, declared_type)


web_helpers.build_samples(Path(tempfile.mkdtemp()))
reader.read_document = read
writer.ask_ai = web_helpers.fake_ai
web.main()
