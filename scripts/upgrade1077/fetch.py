"""Fetch only the stable release and the matching tag and main build artifacts."""

import hashlib
import json
import platform
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

repo = "itsflownium/mercury-hermes-rust-rewrite"
commit = "ee80a11eb683a212901026cd15055d0fbe917826"
work = Path(sys.argv[1]).resolve()
work.mkdir(exist_ok=True)
os_name, package, expected = {
    "Darwin": (
        "macOS",
        "Mercury-macOS.dmg",
        "e8de99511646efd5fdec7ba98a8335717e2755bb07c6a7431099dc9549d148cb",
    ),
    "Linux": (
        "Linux",
        "Mercury-linux-x86_64.tar.gz",
        "8d9d40d09fc4430fd2ec7295488dbba2aaca0e3dc2aa959723f1cc203d0b5232",
    ),
    "Windows": (
        "Windows",
        "Mercury-windows-AMD64-setup.exe",
        "654902b87df18f3430db1b45aea02a296460fb2d39af142aa68a5a9d1326f64e",
    ),
}[platform.system()]


def sha(path):
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def api(route):
    return json.loads(
        subprocess.check_output(["gh", "api", f"repos/{repo}/actions/{route}"])
    )


def acquire(label, number, ref):
    run = api(f"runs/{number}")
    assert (
        run["event"] == "push"
        and run["head_sha"] == commit
        and run["head_branch"] == ref
    )
    name = "Mercury-" + os_name
    deadline = time.monotonic() + 45 * 60
    while True:
        matches = [
            a
            for a in api(f"runs/{number}/artifacts")["artifacts"]
            if a["name"] == name and not a["expired"]
        ]
        if matches:
            assert len(matches) == 1
            break
        if (
            time.monotonic() > deadline
            or api(f"runs/{number}")["status"] == "completed"
        ):
            raise RuntimeError(f"{name} unavailable on the pinned tag run")
        print(f"Waiting for {name} on tag run {number}", flush=True)
        time.sleep(45)
    m = matches[0]
    assert m["workflow_run"]["id"] == number and m["workflow_run"]["head_sha"] == commit
    dest = work / label
    dest.mkdir()
    blob = dest / "actions.zip"
    with blob.open("wb") as output:
        subprocess.run(
            [
                "gh",
                "api",
                "--allow-escape-sequences",
                f"repos/{repo}/actions/artifacts/{m['id']}/zip",
            ],
            stdout=output,
            check=True,
        )
    assert "sha256:" + sha(blob) == m["digest"]
    print(label, number, os_name, m["id"], m["digest"])
    with zipfile.ZipFile(blob) as archive:
        for f in archive.namelist():
            if f != Path(f).name or not f.startswith(("Mercury-", "mercury-install-")):
                continue
            assert archive.namelist().count(f) == 1
            with archive.open(f) as source, (dest / f).open("wb") as target:
                shutil.copyfileobj(source, target)
            print(label, f, sha(dest / f))
    blob.unlink()
    assert (dest / package).stat().st_size > 0
    for check in dest.glob("*.sha256"):
        h, file = check.read_text().split()
        assert file.removeprefix("*") == check.stem and sha(dest / check.stem) == h


stable = work / "stable"
stable.mkdir()
subprocess.run(
    [
        "curl",
        "-fsSL",
        "--retry",
        "3",
        "-o",
        str(stable / package),
        f"https://github.com/{repo}/releases/download/v0.5.0/{package}",
    ],
    check=True,
)
assert sha(stable / package) == expected
print("stable", package, expected)
acquire("candidate", 52716906727, "v0.6.0")
later = work / "later"
later.mkdir()
for f in Path("dist").iterdir():
    if f.is_file() and f.name.startswith(("Mercury-", "mercury-install-")):
        shutil.move(f, later / f.name)
        print("later", f.name, sha(later / f.name))
assert (later / package).stat().st_size > 0
for check in later.glob("*.sha256"):
    assert check.read_text().split()[0] == sha(later / check.stem)
