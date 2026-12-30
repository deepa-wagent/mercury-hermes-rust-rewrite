"""Rehearse only with disposable hosts and local fixture data."""

import os
import subprocess
import sys
from pathlib import Path

if os.environ.get("GITHUB_ACTIONS") != "true":
    raise SystemExit("Requires a disposable GitHub-hosted runner")
work = Path(os.environ["RUNNER_TEMP"]) / "upgrade-1077"
for module in ["fetch", "build_probe", "exercise"]:
    env = os.environ.copy()
    if module != "fetch":
        env.pop("GH_TOKEN", None)
    subprocess.run(
        [
            sys.executable,
            "-Bu",
            str(Path(__file__).with_name(module + ".py")),
            str(work),
        ],
        env=env,
        check=True,
    )
