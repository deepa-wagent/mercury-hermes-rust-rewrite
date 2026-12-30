"""Compile the tagged updater functions, unchanged, in a disposable test crate."""

import shutil
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
work = Path(sys.argv[1]).resolve()
p = work / "probe"
shutil.copytree(Path(__file__).parent / "probe", p)
source = (root / "crates/desktop/src/updates.rs").read_text(encoding="utf-8")


def take(a, b):
    start = source.index(a)
    return source[start : source.index(b, start + len(a))]


(p / "src/implementation.rs").write_text(
    "\n".join(
        [
            take("const OWNER:", "#[derive(Clone, Debug)]"),
            take("#[derive(Clone, Debug, PartialEq)]", "impl Update {"),
            take("fn build_number(", "/// Where downloaded updates"),
            take("async fn download(", "fn install(app:"),
            take(
                '#[cfg(any(target_os = "linux", test))]\nfn is_shared_linux_prefix',
                "fn start_download(app:",
            ),
        ]
    ),
    encoding="utf-8",
)
shutil.copyfile(root / "Cargo.lock", p / "Cargo.lock")
subprocess.run(["cargo", "build", "--quiet"], cwd=p, check=True)
