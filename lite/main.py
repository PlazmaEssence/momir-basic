"""
Momir for small Pis (Zero W): the card app, upload app and print service in
one process instead of three, so the libraries they share load only once.

Same pages on the same ports as the full setup (8000 cards, 8001 upload).
The print service has no port of its own here. Building the card database
needs far more memory than a Zero W has, so it's built on a computer and
copied over by scripts/deploy_lite.sh, and rebuilding is turned off.

Run:  python3 -m lite.main
"""
import asyncio
import signal

import anyio.to_thread
import uvicorn

import printsvc.main as printsvc
from app import build_db, printsvc_client
from app import main as cards
from upload import main as upload

# Each worker thread costs memory, and a Zero W has one slow core anyway.
MAX_WORKER_THREADS = 4


class Server(uvicorn.Server):
    def install_signal_handlers(self):
        pass  # older uvicorn; two servers would fight over the handlers

    def capture_signals(self):
        import contextlib
        return contextlib.nullcontext()


def _server(app, port: int) -> Server:
    return Server(uvicorn.Config(app, host="0.0.0.0", port=port, access_log=False, ws="none"))


async def serve() -> None:
    anyio.to_thread.current_default_thread_limiter().total_tokens = MAX_WORKER_THREADS
    servers = [_server(cards.app, 8000), _server(upload.app, 8001)]

    def stop():
        for s in servers:
            s.should_exit = True

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop)
    async with printsvc.lifespan(printsvc.app):
        try:
            await asyncio.gather(*(s.serve() for s in servers))
        finally:
            printsvc.state.driver.close()


def main() -> None:
    if not build_db.DB_PATH.exists():
        raise SystemExit(f"{build_db.DB_PATH} is missing. Run scripts/deploy_lite.sh on your computer.")
    printsvc_client.use_local(printsvc)
    asyncio.run(serve())


if __name__ == "__main__":
    main()
