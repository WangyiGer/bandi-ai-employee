from __future__ import annotations

import os
import subprocess
import sys

from bandi import config
from bandi.feishu.instance_lock import InstanceLock


def test_instance_lock_is_cross_process(tmp_path):
    path = tmp_path / "feishu.lock"
    lock = InstanceLock(path).acquire()
    try:
        script = (
            "import sys\n"
            "from bandi.feishu.instance_lock import InstanceLock\n"
            "try:\n"
            "    InstanceLock(sys.argv[1]).acquire()\n"
            "except Exception:\n"
            "    raise SystemExit(0)\n"
            "raise SystemExit(1)\n"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(config.ROOT / "v2")
        result = subprocess.run(
            [sys.executable, "-c", script, str(path)],
            capture_output=True, text=True, timeout=15, env=env, check=False,
        )
        assert result.returncode == 0, result.stderr
    finally:
        lock.release()
    retry = InstanceLock(path).acquire()
    retry.release()
