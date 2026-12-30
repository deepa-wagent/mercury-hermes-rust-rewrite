"""Set an isolated test version in a disposable runner's checkout. Never publish it."""

import json
import os
import subprocess
import tomllib
from pathlib import Path

if (
    os.environ.get("GITHUB_REF") != "refs/heads/verification/1077-v0.6.0"
    or os.environ.get("GITHUB_ACTIONS") != "true"
):
    raise SystemExit("Only for the disposable upgrade rehearsal")
repo = Path.cwd().resolve()
for path in ["Cargo.lock", "Cargo.toml", "packaging/macos/Info.plist"]:
    assert (
        subprocess.check_output(["git", "show", "HEAD:" + path]).decode().splitlines()
        == Path(path).read_text().splitlines()
    )
metadata = json.loads(
    subprocess.check_output(
        ["cargo", "metadata", "--format-version", "1", "--no-deps", "--locked"]
    )
)
names = {
    p["name"]
    for p in metadata["packages"]
    if p["version"] == "0.6.0"
    and tomllib.loads(Path(p["manifest_path"]).read_text())["package"]["version"]
    == {"workspace": True}
}
assert len(names) == 41
manifest = repo / "Cargo.toml"
lock = repo / "Cargo.lock"
old = lock.read_text()
for name in names:
    key = f'name = "{name}"\nversion = "0.6.0"'
    assert old.count(key) == 1
    old = old.replace(key, key.replace("0.6.0", "0.6.1"))
lock.write_text(old)
block = '[workspace.package]\nedition = "2024"\nversion = "0.6.0"'
assert block in manifest.read_text()
manifest.write_text(
    manifest.read_text().replace(block, block.replace("0.6.0", "0.6.1"))
)
plist = repo / "packaging/macos/Info.plist"
plist.write_text(
    plist.read_text().replace("<string>0.6.0</string>", "<string>0.6.1</string>")
)
subprocess.run(
    ["cargo", "metadata", "--format-version", "1", "--no-deps", "--locked"],
    stdout=subprocess.DEVNULL,
    check=True,
)
print("Isolated v0.6.1 test build from v0.6.0 sources. Never upload or publish.")
