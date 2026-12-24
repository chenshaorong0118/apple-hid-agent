"""Exercise both entry points with stub commands, never a real clone or install."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "install.sh"
BASH = shutil.which("bash") or r"C:\Program Files\Git\bin\bash.exe"


def test_firmware_workflow():
    yaml = pytest.importorskip("yaml")  # supplied by the OCR extra in CI
    workflow = yaml.load((ROOT / ".github/workflows/firmware.yml").read_text(), Loader=yaml.BaseLoader)
    events = workflow["on"]
    assert set(events) == {"push", "pull_request", "release", "workflow_dispatch"}
    assert events["push"]["branches"] == ["main"]
    for event in ("push", "pull_request"):
        assert events[event]["paths"] == ["firmware/**", ".github/workflows/firmware.yml"]
    assert events["release"]["types"] == ["published"]
    assert workflow["permissions"] == {"contents": "read"}
    build = workflow["jobs"]["build-esp32s3"]
    assert build["runs-on"] == "ubuntu-latest"
    commands = "\n".join(step.get("run", "") for step in build["steps"])
    for expected in ("core update-index", "esp32:esp32@3.3.12", "NimBLE-Arduino@2.5.1",
                     "esp32:esp32:esp32s3:USBMode=default,CDCOnBoot=cdc,FlashSize=4M,PSRAM=disabled,PartitionScheme=huge_app,FlashMode=dio",
                     "--output-dir build-out", "test -s build-out/ihidcore_hub.ino.merged.bin",
                     "sha256sum ihidcore-hub-esp32s3-merged.bin > SHA256SUMS.txt"):
        assert expected in commands
    upload = workflow["jobs"]["upload-release"]
    assert upload["if"] == "github.event_name == 'release'"
    assert upload["needs"] == "build-esp32s3"
    assert upload["permissions"] == {"contents": "write"}
    assert build["steps"][-1]["with"]["name"] == upload["steps"][0]["with"]["name"] == "ihidcore-hub-esp32s3-firmware"
    assert 'gh release upload "$TAG"' in upload["steps"][-1]["run"]


def test_pages_flasher_workflow():
    yaml = pytest.importorskip("yaml")
    workflow = yaml.load((ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    events = workflow["on"]
    assert set(events) == {"push", "workflow_dispatch"}
    assert events["push"]["branches"] == ["main"]
    assert workflow["permissions"] == {"contents": "read", "pages": "write", "id-token": "write"}
    build = workflow["jobs"]["build-pages"]
    commands = "\n".join(step.get("run", "") for step in build["steps"])
    for expected in (
        "esp32:esp32@3.3.12",
        "NimBLE-Arduino@2.5.1",
        "esp32:esp32:esp32s3:USBMode=default,CDCOnBoot=cdc,FlashSize=4M,PSRAM=disabled,PartitionScheme=huge_app,FlashMode=dio",
        "ihidcore-hub-esp32s3-bootloader.bin",
        "ihidcore-hub-esp32s3-partitions.bin",
        "ihidcore-hub-esp32s3-boot_app0.bin",
        "ihidcore-hub-esp32s3-app.bin",
        "ihidcore-hub-esp32s3-merged.bin",
        "build-info.json",
        "overlaps NVS",
    ):
        assert expected in commands
    assert workflow["jobs"]["deploy"]["needs"] == "build-pages"

    html = (ROOT / "web-flasher/index.html").read_text(encoding="utf-8")
    assert "esp-web-tools@10/dist/web/install-button.js" in html
    assert 'manifest="./manifest.json"' in html
    assert "Erase device" in html
    manifest = json.loads((ROOT / "web-flasher/manifest.json").read_text(encoding="utf-8"))
    # Without Improv Serial, esp-web-tools@10 erases the full flash when this is false.
    assert manifest["new_install_prompt_erase"] is True
    assert manifest["builds"] == [
        {
            "chipFamily": "ESP32-S3",
            "parts": [
                {"path": "./ihidcore-hub-esp32s3-bootloader.bin", "offset": 0},
                {"path": "./ihidcore-hub-esp32s3-partitions.bin", "offset": 32768},
                {"path": "./ihidcore-hub-esp32s3-boot_app0.bin", "offset": 57344},
                {"path": "./ihidcore-hub-esp32s3-app.bin", "offset": 65536},
            ],
        }
    ]


def test_script_safety():
    script = SCRIPT.read_bytes()
    assert script.startswith(b"#!/usr/bin/env bash\nset -euo pipefail\n")
    assert b"\r" not in script
    for forbidden in (b"sudo", b"systemctl", b"esptool", b"install-linux.sh"):
        assert forbidden not in script
    subprocess.run([BASH, "-n", str(SCRIPT)], check=True)


@pytest.mark.parametrize("flag,extra", [("", "mcp"), ("--all", "all"), ("--with-ocr", "all")])
def test_installer(tmp_path, flag, extra):
    repo = tmp_path / "test repo"
    (repo / "src/iphone_hub").mkdir(parents=True)
    (repo / "pyproject.toml").touch()
    (repo / ".env.example").write_text("DEFAULT=1\n")
    shutil.copyfile(SCRIPT, repo / "install.sh")
    # Keep stubs in the same shell even when reading the installer from stdin.
    stub = """
uv() { echo "uv called: $*"; }
git() { echo "unexpected git" >&2; return 1; }
curl() { return 1; }
"""
    env = dict(os.environ, BASH_ENV=str(tmp_path / "stubs"))
    (tmp_path / "stubs").write_text(stub, newline="\n")
    args = [flag] if flag else []
    for piped in (False, True):
        run = subprocess.run([BASH, *(["-s", "--"] if piped else ["install.sh"]), *args],
                             input=SCRIPT.read_bytes() if piped else None, cwd=repo, env=env,
                             capture_output=True, check=True)
        assert f"uv called: sync --locked --extra {extra}".encode() in run.stdout
        assert b"bash scripts/uxplay-runner.sh" in run.stdout
        assert b"uv run --no-sync hub serve" in run.stdout
        assert (repo / ".env").read_text() == ("KEEP=1" if piped else "DEFAULT=1\n")
        (repo / ".env").write_text("KEEP=1")


def test_external_checkout(tmp_path):
    shutil.copyfile(SCRIPT, tmp_path / "install.sh")
    stubs = tmp_path / "stubs"
    stubs.write_text("""
uv() { echo "uv $*"; }
git() {
    echo "git $*" >> commands
    if [[ $1 == clone ]]; then
        mkdir -p "$3/.git" "$3/src/iphone_hub"
        touch "$3/pyproject.toml"
    elif [[ $3 == status ]]; then
        printf '%s' "$DIRTY"
    elif [[ $3 != pull || $4 != --ff-only ]]; then
        return 1
    fi
}
""", newline="\n")
    def run(dirty):
        return subprocess.run([BASH, "install.sh", "--dir", "target dir"], cwd=tmp_path,
                              env=dict(os.environ, BASH_ENV=str(stubs), DIRTY=dirty),
                              capture_output=True, text=True)

    assert run("").returncode == 0
    assert run("").returncode == 0
    dirty = run(" M README.md")
    assert dirty.returncode and "uncommitted" in dirty.stderr and "uv sync" not in dirty.stdout
    commands = (tmp_path / "commands").read_text()
    assert "clone https://github.com/chenshaorong0118/apple-hid-agent.git target dir" in commands
    assert commands.count("pull --ff-only") == 1
