"""Run the agent Worker: python -m worker

Reads the persisted mode from the data directory so a restart after a crash
uses the same provider and task queue. Serves a small status endpoint on
WORKER_STATUS_PORT (loopback) that the web app and scripts read instead of a
Workflow Query.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
import time

from shared.config import load_settings
from shared.modes import MODE_LIVE, read_mode
from worker.runtime import build_worker, connect_worker_client

log = logging.getLogger("worker")


async def _serve_status(host: str, port: int, info: dict) -> asyncio.base_events.Server:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=2)
            while (await asyncio.wait_for(reader.readline(), timeout=2)) not in (b"\r\n", b"\n", b""):
                pass
            path = request_line.decode(errors="replace").split(" ")[1] if b" " in request_line else "/"
            if path.startswith("/health"):
                body, status = json.dumps({**info, "status": "ok", "uptime_s": round(time.monotonic() - info["_t0"], 1)}, default=str), "200 OK"
            else:
                body, status = json.dumps({"error": "not found"}), "404 Not Found"
            payload = body.encode()
            writer.write(
                f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode()
                + payload
            )
            await writer.drain()
        except Exception:  # noqa: BLE001
            pass
        finally:
            writer.close()

    return await asyncio.start_server(handle, host, port)


async def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = load_settings()
    mode = read_mode(settings.data_dir)
    if mode == MODE_LIVE and not os.environ.get("OPENAI_API_KEY"):
        log.error("live mode needs OPENAI_API_KEY in the Worker's environment; start with --rehearsal for the scripted model")
        return 2
    client = await connect_worker_client(settings, mode)
    worker = build_worker(client, settings.task_queue)
    info = {"_t0": time.monotonic(), "mode": mode, "task_queue": settings.task_queue, "pid": os.getpid(),
            "namespace": settings.temporal_namespace, "temporal_address": settings.temporal_address}
    status_server = await _serve_status(settings.bind_host, settings.worker_status_port, info)
    log.info("worker running: mode=%s task_queue=%s status=%s", mode, settings.task_queue, settings.worker_status_url)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    run = asyncio.create_task(worker.run())
    await asyncio.wait([run, asyncio.create_task(stop.wait())], return_when=asyncio.FIRST_COMPLETED)
    status_server.close()
    if not run.done():
        log.info("shutting down gracefully")
        await worker.shutdown()
    await run
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
