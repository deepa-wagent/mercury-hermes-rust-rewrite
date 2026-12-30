"""Run the installed native updater with a private transport and a disposable home."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from packages import sha


class Terminal:
    def __init__(self, work, root, env):
        self.work = work
        self.root = root
        self.bin = root / "home" / ".local" / "bin"
        self.prefix = root / "private-tools"
        self.prefix.mkdir()
        arch = {
            "darwin": "Darwin-arm64",
            "win32": "Windows-x86_64",
            "linux": "Linux-x86_64",
        }[sys.platform]
        suffix = ".exe" if os.name == "nt" else ""
        self.exe = self.bin / ("mercury-cli" + suffix)
        self.archive = "Mercury-cli-" + arch + ".tar.gz"
        self.receipt = self.bin / ".mercury-terminal" / "receipt"
        self.env = dict(env, TEST_ARCHIVE=self.archive, TEST_BIN=str(self.bin))
        tool = self.prefix / ("curl" + suffix)
        subprocess.run(
            [
                "rustc",
                "--edition",
                "2024",
                str(Path(__file__).with_name("fixture_download.rs")),
                "-o",
                str(tool),
            ],
            check=True,
        )
        self.env["PATH"] = str(self.prefix) + os.pathsep + self.env["PATH"]
        installer = self.work / "candidate" / ("mercury-install-" + arch + suffix)
        if os.name == "nt":
            # Keep the offline transport next to both test programs. Windows
            # can resolve the system copy before the process's inherited PATH.
            assert self.bin.is_relative_to(root) and not self.bin.exists()
            self.bin.mkdir(parents=True)
            shutil.copyfile(tool, self.bin / tool.name)
            shutil.copyfile(installer, self.prefix / installer.name)
            installer = self.prefix / installer.name
            # An accidental network lookup must fail even when public Latest
            # happens to point to the same version as the fixture.
            self.env.update(
                HTTPS_PROXY="http://127.0.0.1:1", NO_PROXY="127.0.0.1,localhost"
            )
        else:
            installer.chmod(0o700)
        self.launch("candidate", installer)
        self.check("candidate")
        print("PASS installed terminal from verified candidate archive")

    def launch(self, label, *args, interrupted=False):
        settings = dict(self.env, TEST_STAGE=str(self.work / label))
        if interrupted:
            settings["TEST_INTERRUPTION"] = "1"
        result = subprocess.run(
            args,
            cwd=self.prefix,
            env=settings,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=90,
            text=True,
            errors="replace",
            check=False,
        )
        if (result.returncode == 0) == interrupted:
            raise RuntimeError(
                f"Terminal result {result.returncode}: " + result.stderr[-380:]
            )
        if interrupted:
            assert "Could not download the Mercury release" in result.stderr
        return result.stdout

    def check(self, label):
        package, binary = self.receipt.read_text().splitlines()
        assert package == sha(self.work / label / self.archive) and binary == sha(
            self.exe
        )
        assert (self.receipt.parent / "Reliquary-NOTICE").is_file()
        expected = "0.6.1" if label == "later" else "0.6.0"
        assert expected in self.launch(label, self.exe, "--version")
        assert "openrouter" in self.launch(label, self.exe, "providers")
        print("Terminal receipt", label, package, binary)

    def test_chat(self, label, sid):
        answer = self.launch(
            label, self.exe, "--session", sid, "chat", "Terminal follow-up " + label
        )
        assert answer.strip() == "OK", answer[:140]
        print("PASS terminal continued existing session", label)

    def update(self):
        prior = self.receipt.read_bytes()
        if sha(self.work / "candidate" / self.archive) == sha(
            self.work / "later" / self.archive
        ):
            raise RuntimeError("A distinct staged terminal package is required")
        self.launch("later", self.exe, "update", interrupted=True)
        assert self.receipt.read_bytes() == prior and not list(
            self.bin.glob(".mercury-install-*")
        )
        self.check("candidate")
        self.launch("later", self.exe, "update")
        self.check("later")
        after = self.receipt.read_bytes()
        self.launch("later", self.exe, "update")
        assert (
            prior.splitlines()[1] != after.splitlines()[1]
            and self.receipt.read_bytes() == after
        )
        print(
            "PASS interrupted transfer, stable retry and no-op repeat through installed CLI"
        )
