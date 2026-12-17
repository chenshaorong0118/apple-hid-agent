"""Use the precise Windows system clock for producer-frame tests on legacy Python."""

import sys
import time

import pytest


@pytest.fixture(scope="session", autouse=True)
def precise_windows_clock():
    # Before CPython 3.13 the Windows wall clock can quantize a mock HID dispatch
    # and the subsequent producer frame to the same 15.6 ms tick. Keep the strict
    # frame > dispatch check and use the actual higher-resolution UTC clock.
    if sys.platform != "win32" or time.get_clock_info("time").implementation != "GetSystemTimeAsFileTime()":
        yield
        return

    import ctypes

    read = ctypes.windll.kernel32.GetSystemTimePreciseAsFileTime
    read.argtypes = [ctypes.POINTER(ctypes.c_ulonglong)]
    read.restype = None

    def utc_ns():
        stamp = ctypes.c_ulonglong()
        read(ctypes.byref(stamp))
        return (stamp.value - 116444736000000000) * 100

    with pytest.MonkeyPatch.context() as clock:
        clock.setattr(time, "time_ns", utc_ns)
        clock.setattr(time, "time", lambda: utc_ns() / 1e9)
        yield
