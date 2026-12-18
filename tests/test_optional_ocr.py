import sys

import numpy as np
import pytest

from iphone_hub.uitree import UITreeBuilder


def test_missing_ocr_explains_install_and_alternatives(monkeypatch):
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", None)
    builder = UITreeBuilder()
    with pytest.raises(RuntimeError) as error:
        builder.build(np.zeros((64, 64, 3), dtype=np.uint8))
    for hint in ("uv sync --locked --extra all", "VISION_BACKEND=live", "VISION_BACKEND=flash_grid"):
        assert hint in str(error.value)
