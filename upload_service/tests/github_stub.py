"""In-memory stand-in for the parts of GitHub's git data API the publisher uses."""

from __future__ import annotations

import base64
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


REPO = "robert-p-rez/my-cookbook"
BRANCH = "hermes"
INITIAL = "a" * 40


class StubGitHub:
    def __init__(self, files: dict[str, str], reject_patch_once: bool = False):
        self.files = dict(files)
        self.commits: dict[str, dict] = {}
        self.trees: dict[str, dict[str, str]] = {}
        self.blobs: dict[str, str] = {}
        self.snapshots: dict[str, dict[str, str]] = {}
        self.requests: list[tuple[str, str]] = []
        self._counter = 0
        initial_tree = "t0"
        self.trees[initial_tree] = {path: f"blob-{i}" for i, path in enumerate(files)}
        for i, text in enumerate(files.values()):
            self.blobs[f"blob-{i}"] = text
        self.commits[INITIAL] = {"tree": initial_tree, "parents": [], "message": "initial"}
        self.snapshots[INITIAL] = dict(files)
        self.ref = INITIAL
        self.reject_patch_once = reject_patch_once
        self.refuse = False

    def seed(self, path: str, text: str) -> None:
        """Add a file to the initial tree so it exists before the publish."""
        sha = self._id("b")
        self.blobs[sha] = text
        self.files[path] = text
        self.trees["t0"][path] = sha
        self.snapshots[INITIAL][path] = text

    def _id(self, prefix: str) -> str:
        self._counter += 1
        return f"{prefix}{self._counter:039x}"

    def handle(self, method: str, path: str, body: bytes) -> tuple[int, dict]:
        self.requests.append((method, path))
        split = urlsplit(path)
        route = split.path
        payload = json.loads(body) if body else {}
        prefix = f"/repos/{REPO}"

        if method == "GET" and route == f"{prefix}/git/ref/heads/{BRANCH}":
            if self.refuse:
                return 401, {"message": "Bad credentials"}
            return 200, {"ref": f"refs/heads/{BRANCH}", "object": {"sha": self.ref, "type": "commit"}}

        if method == "GET" and route.startswith(f"{prefix}/git/commits/"):
            sha = route.rsplit("/", 1)[1]
            commit = self.commits.get(sha)
            if not commit:
                return 404, {"message": "Not Found"}
            return 200, {
                "sha": sha,
                "tree": {"sha": commit["tree"]},
                "parents": [{"sha": parent} for parent in commit["parents"]],
                "message": commit["message"],
            }

        if method == "GET" and route.startswith(f"{prefix}/contents/"):
            file_path = route[len(f"{prefix}/contents/"):]
            if file_path not in self.files:
                return 404, {"message": "Not Found"}
            encoded = base64.b64encode(self.files[file_path].encode("utf-8")).decode("ascii")
            return 200, {
                "type": "file",
                "path": file_path,
                "encoding": "base64",
                "content": encoded,
            }

        if method == "POST" and route == f"{prefix}/git/blobs":
            text = payload["content"]
            if payload.get("encoding") == "base64":
                text = base64.b64decode(text).decode("utf-8")
            sha = self._id("b")
            self.blobs[sha] = text
            return 201, {"sha": sha}

        if method == "POST" and route == f"{prefix}/git/trees":
            tree = dict(self.trees[payload["base_tree"]])
            for entry in payload["tree"]:
                tree[entry["path"]] = entry["sha"]
            sha = self._id("t")
            self.trees[sha] = tree
            return 201, {"sha": sha}

        if method == "POST" and route == f"{prefix}/git/commits":
            sha = self._id("c")
            tree = self.trees[payload["tree"]]
            snapshot = {path: self.blobs[blob] for path, blob in tree.items()}
            self.commits[sha] = {
                "tree": payload["tree"],
                "parents": list(payload.get("parents", [])),
                "message": payload.get("message", ""),
            }
            self.snapshots[sha] = snapshot
            return 201, {"sha": sha}

        if method == "PATCH" and route == f"{prefix}/git/refs/heads/{BRANCH}":
            if self.reject_patch_once:
                self.reject_patch_once = False
                return 422, {"message": "Update is not a fast forward"}
            new_sha = payload["sha"]
            commit = self.commits.get(new_sha)
            if not commit or (commit["parents"] != [self.ref] and not payload.get("force")):
                return 422, {"message": "Update is not a fast forward"}
            self.ref = new_sha
            self.files = dict(self.snapshots[new_sha])
            return 200, {"ref": f"refs/heads/{BRANCH}", "object": {"sha": new_sha}}

        return 404, {"message": f"stub has no route for {method} {route}"}


@contextmanager
def serve_stub(files: dict[str, str], **options):
    state = StubGitHub(files, **options)

    class Handler(BaseHTTPRequestHandler):
        def _serve(self, method: str):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length else b""
            status, payload = state.handle(method, self.path, body)
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self):
            self._serve("GET")

        def do_POST(self):
            self._serve("POST")

        def do_PATCH(self):
            self._serve("PATCH")

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        assert not thread.is_alive()
