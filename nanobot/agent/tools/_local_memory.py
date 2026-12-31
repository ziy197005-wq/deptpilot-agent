"""Check the memory of the machine serving Ollama, including over the VM tunnel."""
import asyncio
import ctypes
import math
import os
import socket
import sys


def _host_gib():
    # A missing or broken tunnel must never be treated as unlimited memory.
    try:
        with socket.create_connection(("127.0.0.1", 11435), timeout=0.7) as conn:
            with conn.makefile("rb") as stream:
                line = stream.readline(32)
                value = float(line)
                if line.endswith(b"\n") and math.isfinite(value) and value >= 0:
                    return value
    except (OSError, ValueError):
        pass
    return 0.0


def available_gib():
    if os.getenv("NANOBOT_RAG_HOST_GUARD") == "1":
        return _host_gib()
    if sys.platform != "win32":
        return None
    # MEMORYSTATUSEX starts with two DWORDs followed by seven DWORDLONGs.
    status = (ctypes.c_uint64 * 8)()
    status[0] = ctypes.sizeof(status)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return status[2] / 2**30
    return None


def _minimum_gib(embedding):
    return 3.0 if embedding else 3.5


def room_for_model(*, embedding=False):
    free = available_gib()
    return free is None or free >= _minimum_gib(embedding)


async def wait_for_release(check=room_for_model):
    """Batch evaluations allow up to 16 half-second pauses between requests."""
    for _ in range(16):
        if check():
            return True
        await asyncio.sleep(0.5)
    return check()


async def ready_for_model(*, embedding=False):
    """Allow the previous Ollama runner to unload, without retrying inference."""
    if os.getenv("NANOBOT_RAG_HOST_GUARD") != "1":
        return room_for_model(embedding=embedding)
    try:
        async with asyncio.timeout(8):
            while True:
                free = await asyncio.to_thread(available_gib)
                if not free:
                    return False
                if free >= _minimum_gib(embedding):
                    return True
                await asyncio.sleep(0.5)
    except TimeoutError:
        return False
