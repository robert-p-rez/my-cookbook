"""Exercise the built submission page and real API, with no live services or data."""

import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from starlette.staticfiles import StaticFiles

from upload_service.app import Settings, create_app


@pytest.fixture(scope="session")
def site(tmp_path_factory):
    destination = tmp_path_factory.mktemp("built-site")
    repo = Path(__file__).resolve().parents[2]
    subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--strict", "-d", str(destination)],
        cwd=repo,
        check=True,
    )
    return destination


@pytest.fixture
def cookbook(page, site, tmp_path, request):
    # Keep the socket open from allocation through startup (no free-port race).
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        uploads = tmp_path / "uploads"
        app = create_app(
            Settings(
                upload_root=uploads,
                allowed_origins=(base,),
                **getattr(request, "param", {}),
            )
        )
        app.mount("/", StaticFiles(directory=site, html=True))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    pytest.fail("local cookbook did not start")
                time.sleep(0.02)
            # The theme can request remote fonts. These fixtures need no network.
            page.route(
                "**/*",
                lambda route: (
                    route.continue_()
                    if route.request.url.startswith(base + "/")
                    else route.abort()
                ),
            )
            page.goto(base + "/submit/")
            yield uploads
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive(), "local cookbook did not shut down"
