"""Isolate devmenu from the developer's machine before it is imported: no real config, no real state."""
import os
import sys
import tempfile
from pathlib import Path

_tmp = Path(tempfile.mkdtemp(prefix="devmenu-tests-"))
os.environ["DEVMENU_CONFIG"] = str(_tmp / "missing-config.yml")
os.environ["XDG_STATE_HOME"] = str(_tmp / "state")
os.environ["DEVMENU_LANG"] = "en"
os.environ.pop("DEVMENU_TUNNEL_TOKEN", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
