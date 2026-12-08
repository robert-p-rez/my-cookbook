"""Submission → private Markdown with a test double at the paid API boundary."""

import time
from threading import Event

from upload_service.tests.test_app import admin_client, public_client, submit


def wait_for(predicate):
    deadline = time.monotonic() + 4
    while not predicate():
        assert time.monotonic() < deadline, "worker did not finish"
        time.sleep(0.02)


def test_submission_automatically_becomes_private_markdown(tmp_path, monkeypatch):
    from upload_service import jobs

    started, release = Event(), Event()

    def convert(directory, manifest, key, model):
        assert manifest["files"] and key == "test-only"
        started.set()
        assert release.wait(2)
        return "# Tomato toast\n\n## Ingredients\n- Tomato\n"

    monkeypatch.setattr(jobs, "convert", convert)
    with public_client(tmp_path, openrouter_api_key="test-only") as client:
        response = submit(client, "Tomato toast")
        assert response.status_code == 201 and "/admin" not in response.text
        sid = response.json()["id"]
        assert started.wait(2)
        release.set()
        admin = admin_client(tmp_path)

        def generation():
            return admin.get("/admin/api/submissions").json()["submissions"][0][
                "generation"
            ]

        wait_for(lambda: generation()["status"] == "ready")
        url = generation()["url"]
        assert client.get(url).status_code == 401
        result = admin.get(url)
        assert result.status_code == 200 and result.text.startswith("# Tomato toast")
        assert "attachment" in result.headers["content-disposition"]
        assert (tmp_path / sid / "generation" / "recipe.md").read_text() == result.text


def test_transient_failure_retries_after_restart_not_after_success(
    tmp_path, monkeypatch
):
    from upload_service import jobs

    outcomes = iter([TimeoutError(), "# Recipe"])
    attempts = []

    def convert(*_args):
        attempts.append(1)
        value = next(outcomes)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(jobs, "convert", convert)
    # No lifespan here: simulate an accepted job whose process stopped before conversion.
    client = public_client(tmp_path, openrouter_api_key="fixture")
    sid = submit(client).json()["id"]
    job = tmp_path / sid / "generation"
    now = time.time()

    def restart(at):
        jobs.Worker(tmp_path, "fixture", "model").process(job, now=at)

    restart(now)
    assert jobs.generation(job.parent)["status"] == "queued"
    restart(now)
    assert len(attempts) == 1
    restart(now + 3600)
    restart(now + 7200)
    assert (job / "recipe.md").read_text() == "# Recipe" and len(attempts) == 2


def test_deleting_input_discards_inflight_markdown(tmp_path, monkeypatch):
    from upload_service import jobs

    started, release, finished = Event(), Event(), Event()

    def convert(*_args):
        started.set()
        release.wait(3)
        finished.set()
        return "# Removed recipe"

    monkeypatch.setattr(jobs, "convert", convert)
    with public_client(tmp_path, openrouter_api_key="fixture") as client:
        receipt = submit(client).json()
        assert started.wait(2)
        admin = admin_client(tmp_path)
        url = f"/admin/api/submissions/{receipt['id']}"
        filename = receipt["files"][0]["filename"]
        assert admin.delete(f"{url}/files/{filename}").status_code == 200
        release.set()
        assert finished.wait(2)
    assert admin.get(url + "/recipe.md").status_code == 404
    assert not (tmp_path / receipt["id"] / "generation").exists()


def test_no_key_does_not_enqueue_or_backfill(tmp_path):
    client = public_client(tmp_path)
    sid = submit(client).json()["id"]
    with public_client(tmp_path, openrouter_api_key="fixture"):
        assert (
            "generation"
            not in admin_client(tmp_path)
            .get("/admin/api/submissions")
            .json()["submissions"][0]
        )
    assert not (tmp_path / sid / "generation").exists()


def test_repeated_provider_failures_stop_without_destroying_inputs(
    tmp_path, monkeypatch
):
    from upload_service import jobs

    calls = []

    def unavailable(*_args):
        calls.append(1)
        raise OSError("sensitive fake provider text")

    monkeypatch.setattr(jobs, "convert", unavailable)
    receipt = submit(public_client(tmp_path, openrouter_api_key="fixture")).json()
    directory = tmp_path / receipt["id"]
    worker = jobs.Worker(tmp_path, "fixture", "model")
    for hour in range(5):
        worker.process(directory / "generation", now=hour * 3600)
    assert len(calls) == 3
    assert jobs.generation(directory) == {"status": "failed"}
    assert (directory / receipt["files"][0]["filename"]).is_file()
    assert "sensitive" not in (directory / "generation/state.json").read_text()
    assert not (directory / "generation/recipe.md").exists()
