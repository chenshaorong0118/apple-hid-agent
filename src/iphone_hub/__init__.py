"""iphone_hub: Minimal Linux + ESP32-S3 (iHIDCore) iPhone agent hub."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("iphone-hub")
except PackageNotFoundError:
    try:
        __version__ = version("apple-hid-agent")
    except PackageNotFoundError:
        __version__ = "0.3.3"
