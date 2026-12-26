"""Run one desktop-owned Steno HTTP application. stdin EOF releases the instance."""

import asyncio
import json
import os
import socket
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi import HTTPException

from reme.config import resolve_app_config
from reme.core.application import Application


def lock_instance(handle):
    """One managed writer per space, including hosts with different profiles/ports."""
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def model_settings():
    # Only bootstrap writes the shared model cache; workers read local weights.
    components = {}
    backend = os.getenv("EMBEDDING_BACKEND", "local_hf")
    if backend == "local_hf":
        components["as_embedding"] = {"default": {"local_files_only": True}}
    elif backend == "openai":
        components["as_embedding"] = {
            "default": {
                "model": os.environ["EMBEDDING_MODEL_NAME"],
                "credential": {
                    "base_url": os.environ["EMBEDDING_BASE_URL"],
                    "api_key": os.environ["EMBEDDING_API_KEY"],
                },
            },
        }
    if os.getenv("STENO_LLM_STREAM") == "0":
        components["as_llm"] = {"default": {"stream": False}}
    if (
        os.getenv("LLM_BACKEND", "openai") in {"openai", "openai_response"}
        and not os.getenv("LLM_API_KEY", "").strip()
        and urlsplit(os.getenv("LLM_BASE_URL", "")).hostname in {"127.0.0.1", "::1", "localhost"}
    ):
        # The OpenAI SDK requires a non-empty key even for a keyless local server.
        components.setdefault("as_llm", {}).setdefault("default", {})["credential"] = {"api_key": "local"}
    return components


def wait_for_owner():
    if os.name != "nt":
        while os.read(sys.stdin.fileno(), 4096):
            pass
        return
    # A blocking stdin read can stall lazy native imports on Windows
    # (notably SciPy/OpenBLAS) until EOF. Observe closure without blocking.
    import ctypes
    import msvcrt
    import time

    handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
    while ctypes.windll.kernel32.PeekNamedPipe(handle, None, 0, None, None, None):
        time.sleep(0.25)


def run(settings, listener):
    jobs = ["health_check", "status", "list", "load", "search", "write_create_only"]
    if settings["llmConfigured"]:
        jobs.append("auto_memory")
    config = resolve_app_config(
        log_config=False,
        enable_logo=False,
        log_to_file=False,
        log_to_console=False,
        workspace_dir=settings["workspace"],
        components=model_settings(),
        service={
            "host": "127.0.0.1",
            "port": settings["port"],
            "mcp_enabled": False,
            "jobs": jobs,
        },
        jobs={
            "dream_cron": {
                "enabled": settings["autoDreamEnabled"] and settings["llmConfigured"],
                "cron": settings["dreamCron"],
            },
            "resource_watch_loop": {"enabled": settings["llmConfigured"]},
            "proactive_refresh_cron": {"enabled": False},
        },
    )
    # Steno's own lifespan recovers the watched Markdown index before serving jobs.
    app = Application(**config)
    service = app.context.service
    service.build_service(app, api_token=os.environ.pop("REME_API_TOKEN"))
    service.add_jobs(app)
    if not settings["llmConfigured"]:
        # Do not persist raw dialogue or let a model SDK infer an unrelated
        # provider from the desktop process's own environment.
        @service.service.post("/auto_memory")
        async def no_memory_model():
            raise HTTPException(status_code=503, detail="Steno auto memory requires LLM_BASE_URL or LLM_API_KEY")

    service.finalize_service(app)
    print(
        json.dumps(
            {
                "pid": os.getpid(),
                "python": sys.executable,
                "port": service.port,
                "workspace": app.config.workspace_dir,
                "dream": app.config.jobs["dream_cron"].enabled,
                "cron": app.config.jobs["dream_cron"].cron,
                "index": app.config.jobs["index_update_loop"].enabled,
            },
        ),
        file=sys.stderr,
        flush=True,
    )
    server = uvicorn.Server(
        uvicorn.Config(
            service.service,
            host=service.host,
            port=service.port,
            lifespan="on",
            timeout_graceful_shutdown=3,
            access_log=False,
            ws="none",
        ),
    )

    def stop_with_owner():
        try:
            wait_for_owner()
        finally:
            server.should_exit = True

    threading.Thread(target=stop_with_owner, daemon=True).start()
    # The port belongs to this worker before the parent sends credentials.
    print("STENO_LISTENING", flush=True)
    asyncio.run(server.serve(sockets=[listener]))
    if not server.started:
        raise SystemExit(1)


if __name__ == "__main__":
    options = json.loads(sys.argv[1])
    with Path("control/managed.lock").open("a+b") as lock, socket.socket() as sock:
        lock_instance(lock)
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", options["port"]))
        run(options, sock)
