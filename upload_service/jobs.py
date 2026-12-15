"""Durable, single-consumer jobs on the existing private upload volume."""

import fcntl
import json
import logging
import os
import threading
import time


class Rejected(Exception):
    """Input or provider refusal that another attempt will not fix."""


def convert(directory, manifest, key, model):
    from .converter import PermanentFailure, generate_recipe

    try:
        return generate_recipe(directory, manifest, key, model)
    except PermanentFailure:
        raise Rejected from None


def draft_metadata(path):
    """Read only the generated JSON-quoted display fields, never the recipe body."""
    fields = {"title": ""}
    try:
        with path.open(encoding="utf-8") as stream:
            if stream.readline().strip() != "---":
                return fields
            for line in stream:
                if line.strip() == "---":
                    break
                name, _, raw = line.partition(":")
                if name not in ("title", "description"):
                    continue
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(parsed, str) and parsed.strip():
                    fields[name] = parsed.strip()
    except (OSError, UnicodeError):
        pass
    return fields


def generation(directory):
    job = directory / "generation"
    recipe = job / "recipe.md"
    if recipe.is_file():
        return {
            "status": "ready",
            "url": f"/admin/api/submissions/{directory.name}/recipe.md",
            **draft_metadata(recipe),
        }
    if not job.is_dir():
        return None
    try:
        return {"status": json.loads((job / "state.json").read_text())["status"]}
    except FileNotFoundError:
        return {"status": "queued"}


def atomic_write(path, text):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


class Worker:
    def __init__(self, root, key, model):
        self.root, self.key, self.model = root, key, model
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.thread = threading.Thread(
            target=self.run, daemon=True, name="recipe-converter"
        )

    def enqueue(self, directory):
        if self.key:
            (directory / "generation").mkdir(mode=0o700)
            self.wake.set()

    def run(self):
        while not self.stop.is_set():
            self.wake.clear()
            for job in self.root.glob("[0-9a-f]*/generation"):
                if self.stop.is_set():
                    break
                try:
                    self.process(job)
                except FileNotFoundError:
                    pass  # A concurrent admin deletion wins; never recreate a job.
                except (OSError, ValueError, KeyError):
                    logging.getLogger(__name__).error(
                        "Recipe job storage or processing error"
                    )
            self.wake.wait(5)

    def process(self, job, now=None):
        if (job / "recipe.md").is_file():
            return
        # Released by the OS on process death, including during a provider call.
        with (job / "claim").open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            self._claimed(job, time.time() if now is None else now)

    def _claimed(self, job, now):
        path = job / "state.json"
        try:
            state = json.loads(path.read_text())
        except FileNotFoundError:
            state = {}
        if (
            (job / "recipe.md").is_file()
            or state.get("status") == "failed"
            or state.get("retry_at", 0) > now
        ):
            return
        attempt = state.get("attempt", 0) + 1

        def save(status, retry_at=0):
            atomic_write(
                path,
                json.dumps(
                    {"status": status, "attempt": attempt, "retry_at": retry_at}
                ),
            )

        if attempt > 3:
            save("failed")
            return
        save("processing")
        manifest = json.loads((job.parent / "manifest.json").read_text())
        try:
            markdown = convert(job.parent, manifest, self.key, self.model)
        except Rejected:
            save("failed")
        except Exception:  # noqa: BLE001 -- keep provider errors private and bound retries
            save("failed" if attempt == 3 else "queued", now + 60 * attempt)
        else:
            atomic_write(job / "recipe.md", markdown)
