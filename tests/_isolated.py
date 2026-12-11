"""Point antigua_core's runtime data, and every temp file, at a throwaway
directory that's deleted when the suite exits.

Every suite imports this first, before antigua_core, so memories, lists,
timers and caches written during a test land in a temp dir instead of the
live data/ files. Honors an ANTIGUA_DATA_DIR that's already set. Suites
that make their own tempfile.mkdtemp() dirs get them under the same root,
so nothing is left in /tmp (25,000 dirs had piled up there by 2026-11-28).
"""

import atexit
import os
import shutil
import tempfile

_root = tempfile.mkdtemp(prefix="antigua_test_")
tempfile.tempdir = _root           # mkdtemp/NamedTemporaryFile in this process
os.environ["TMPDIR"] = _root       # and in anything it starts
atexit.register(shutil.rmtree, _root, ignore_errors=True)

os.environ.setdefault("ANTIGUA_DATA_DIR", tempfile.mkdtemp(prefix="data_"))
# No voice packs (voices.py) unless a suite installs its own: the code defaults.
os.environ.setdefault("ANTIGUA_VOICES_DIR", tempfile.mkdtemp(prefix="voices_"))
