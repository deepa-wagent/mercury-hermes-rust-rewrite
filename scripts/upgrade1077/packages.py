"""Keep all installation state on a disposable runner. No live release source is changed."""

import contextlib
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run(*args, **kw):
    subprocess.run(list(map(str, args)), timeout=200, check=True, **kw)


@contextlib.contextmanager
def image(dmg, root):
    mount = root / "volume"
    run(
        "hdiutil",
        "attach",
        "-quiet",
        "-readonly",
        "-nobrowse",
        "-mountpoint",
        mount,
        dmg,
    )
    try:
        run("codesign", "--verify", "--deep", "--strict", mount / "Mercury.app")
        yield mount / "Mercury.app"
    finally:
        run("hdiutil", "detach", "-quiet", mount)


class Packages:
    def __init__(self, root, work):
        self.work = work
        self.root = root
        self.install = root / "install"
        self.install.mkdir()
        self.bin = (
            self.install
            / {
                "win32": "Mercury.exe",
                "darwin": "Mercury.app/Contents/MacOS/mercury",
                "linux": "Mercury/bin/mercury",
            }[sys.platform]
        )
        self.name = {
            "linux": "Mercury-linux-x86_64.tar.gz",
            "darwin": "Mercury-macOS.dmg",
            "win32": "Mercury-windows-AMD64-setup.exe",
        }[sys.platform]
        self.hashes = {}

    def setup(self, payload, dest):
        return [
            str(payload),
            "/VERYSILENT",
            "/NORESTART",
            "/SP-",
            "/SUPPRESSMSGBOXES",
            "/NOICONS",
            "/DIR=" + str(dest),
            "/TASKS=",
        ]

    def stage(self):
        # Use the locally built fixture only within this disposable profile.
        exe = "release-rehearsal" + (".exe" if os.name == "nt" else "")
        tool = self.work / "probe" / "target" / "debug" / exe
        local = self.root / "stage"
        local.mkdir()
        payload = self.work / "later" / self.name
        if sys.platform == "linux":
            capture = local / "xdg-open"
            capture.write_text(
                '#!/bin/sh\nset -eu\nprintf "%s" "$1" > "$1/handoff.tmp"\nmv "$1/handoff.tmp" "$1/handoff"\n'
            )
            capture.chmod(0o700)
        run(
            tool,
            payload,
            local,
            self.bin,
            env=dict(
                os.environ,
                HOME=str(self.root / "home"),
                PATH=str(local) + os.pathsep + os.environ["PATH"],
                XDG_DATA_HOME=str(self.root / "home/local"),
                NO_PROXY="127.0.0.1,localhost",
            ),
        )
        verified = local / ("0.6.1-" + self.name)
        assert sha(verified) == sha(payload)
        if sys.platform == "linux":
            prior = Path((local / "preserved").read_text())
            assert sha(prior / "bin/mercury") == self.hashes["candidate"]
        return verified

    def interrupt(self):
        # Stop a real staging process before activation. Never interrupt the active owner.
        payload = self.work / "later" / self.name
        dest = self.root / "partial"
        dest.mkdir()
        with contextlib.ExitStack() as stack:
            if os.name == "nt":
                args = self.setup(payload, dest)
            elif sys.platform == "darwin":
                bundle = stack.enter_context(image(payload, self.root))
                args = ["ditto", bundle, dest / "Mercury.app"]
            else:
                args = ["tar", "xzf", payload, "-C", dest]
            proc = subprocess.Popen(args)
            try:
                until = time.monotonic() + 80
                while (
                    not any(dest.iterdir())
                    and proc.poll() is None
                    and time.monotonic() < until
                ):
                    time.sleep(0.001)
                assert proc.poll() is None and any(dest.iterdir()), (
                    "staging window missed"
                )
                if os.name == "nt":
                    run("taskkill", "/T", "/F", "/PID", proc.pid)
                else:
                    proc.kill()
                assert proc.wait(timeout=15) != 0
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=20)
        shutil.rmtree(dest)
        assert sha(self.bin) == self.hashes["candidate"]
        print("PASS staging interruption preserved installed executable")

    def activate(self, label):
        which = "stable" if label == "restore" else label
        payload = self.stage() if label == "later" else self.work / which / self.name
        if os.name == "nt":
            run(*self.setup(payload, self.install))
        elif sys.platform == "darwin":
            with image(payload, self.root) as app:
                staged = self.root / "new.app"
                run("ditto", app, staged)
                run("codesign", "--verify", "--strict", "--deep", staged)
                if self.bin.exists():
                    (self.install / "Mercury.app").rename(
                        self.root / ("old-" + label + ".app")
                    )
                staged.rename(self.install / "Mercury.app")
        elif label != "later":
            if self.bin.exists():
                (self.install / "Mercury").rename(self.root / ("old-" + label))
            with tarfile.open(payload) as bundle:
                bundle.extractall(self.install, filter="data")
        digest = sha(self.bin)
        if label == "restore":
            assert digest == self.hashes["stable"]
        if label == "candidate":
            assert digest != self.hashes["stable"]
        if label in ("candidate", "later"):
            self.compare(label, digest)
        self.hashes[label] = digest
        print("Activated", label, "SHA256", digest)
        return self.bin

    def compare(self, label, digest):
        if sys.platform == "linux":
            target = self.root / ("debian-" + label)
            run("dpkg-deb", "-x", self.work / label / "Mercury-linux-amd64.deb", target)
            assert sha(target / "opt/mercury/bin/mercury") == digest
            assert os.readlink(target / "usr/bin/mercury") == "/opt/mercury/bin/mercury"
        else:
            filename, item = (
                ("Mercury-macOS.zip", "Mercury.app/Contents/MacOS/mercury")
                if sys.platform == "darwin"
                else ("Mercury-windows-AMD64.zip", "Mercury/Mercury.exe")
            )
            with (
                zipfile.ZipFile(self.work / label / filename) as archive,
                archive.open(item) as f,
            ):
                assert hashlib.file_digest(f, "sha256").hexdigest() == digest
        print("PASS packaged executable matches alternate distribution", label)
