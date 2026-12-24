"""Exercise real cold imports; in-process tests may have already loaded the full stack."""

import subprocess
import sys

import pytest


@pytest.mark.parametrize("statement", [
    "import iphone_hub.hid",
    "import iphone_hub.mcp_tools",
    """from iphone_hub.cli import main
try:
    main(["--help"])
except SystemExit as exc:
    assert exc.code == 0
else:
    raise AssertionError("help must terminate before command dispatch")
""",
])
def test_clients_and_help_do_not_import_the_device_runtime(statement):
    # This check is meaningful even with every extra installed.
    program = statement + """
import sys
blocked = {"iphone_hub.bt_audio", "iphone_hub.screen", "iphone_hub.manual_control",
           "cv2", "openai", "websockets", "rapidocr_onnxruntime"}
assert not blocked.intersection(sys.modules), sorted(blocked.intersection(sys.modules))
"""
    subprocess.run([sys.executable, "-c", program], check=True, timeout=15)
