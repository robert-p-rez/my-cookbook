from __future__ import annotations

from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image

from upload_service.app import Settings, create_app


ORIGIN = "https://cook.perezdev.com"
LAN_ORIGIN = "https://cookbook.home.arpa"
ADMIN_EMAIL = "gabby@example.com"


def image_bytes(color: str = "tomato") -> bytes:
    output = BytesIO()
    Image.new("RGB", (32, 24), color=color).save(output, format="JPEG")
    return output.getvalue()


def public_client(tmp_path, **overrides) -> TestClient:
    """A visitor with no identity at all — just a browser origin."""
    settings = Settings(
        upload_root=tmp_path,
        allowed_origins=(ORIGIN, LAN_ORIGIN),
        **overrides,
    )
    return TestClient(create_app(settings), base_url=ORIGIN, headers={"Origin": ORIGIN})


def admin_client(tmp_path, **overrides) -> TestClient:
    """A reviewer who arrived through Cloudflare Access."""
    settings = Settings(
        upload_root=tmp_path,
        allowed_origins=(ORIGIN, LAN_ORIGIN),
        **overrides,
    )
    return TestClient(
        create_app(settings),
        base_url=ORIGIN,
        headers={
            "Origin": ORIGIN,
            "Cf-Access-Authenticated-User-Email": ADMIN_EMAIL,
            "Cf-Access-User-Id": "user-123",
        },
    )


def submit(client: TestClient, title: str = "Test recipe", **data):
    return client.post(
        "/api/submissions",
        data={"title": title, **data},
        files=[("images", ("front.jpg", image_bytes(), "image/jpeg"))],
    )


# --- public surface -------------------------------------------------------


def test_anyone_can_submit_without_signing_in(tmp_path) -> None:
    client = public_client(tmp_path)

    response = submit(client, "Grandma's apple pie", notes="Front and back")

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["title"] == "Grandma's apple pie"
    assert len(body["images"]) == 1


def test_receipt_exposes_no_private_urls(tmp_path) -> None:
    client = public_client(tmp_path)

    response = submit(client)

    assert response.status_code == 201
    assert "url" not in response.json()["images"][0]
    assert "/api/admin" not in response.text


def test_submission_is_not_listable_by_a_visitor(tmp_path) -> None:
    client = public_client(tmp_path)
    submit(client)

    # /api/submissions is a POST-only public route; the queue moved to the
    # admin surface, so a visitor cannot read submissions back.
    assert client.get("/api/submissions").status_code == 405


def test_cross_site_origin_is_refused(tmp_path) -> None:
    client = public_client(tmp_path)

    response = client.post(
        "/api/submissions",
        data={"title": "From elsewhere"},
        files=[("images", ("a.jpg", image_bytes(), "image/jpeg"))],
        headers={"Origin": "https://evil.example.com"},
    )

    assert response.status_code == 403
    assert list(tmp_path.iterdir()) == []


def test_lan_origin_is_allowed(tmp_path) -> None:
    client = public_client(tmp_path)

    response = client.post(
        "/api/submissions",
        data={"title": "Via the LAN portal"},
        files=[("images", ("a.jpg", image_bytes(), "image/jpeg"))],
        headers={"Origin": LAN_ORIGIN},
    )

    assert response.status_code == 201, response.text


def test_repeat_submissions_are_rate_limited(tmp_path) -> None:
    client = public_client(tmp_path, submissions_per_window=2, rate_limit_window_seconds=600)

    assert submit(client, "First").status_code == 201
    assert submit(client, "Second").status_code == 201

    blocked = submit(client, "Third")
    assert blocked.status_code == 429
    assert "Too many submissions" in blocked.json()["detail"]


def test_title_and_notes_are_validated(tmp_path) -> None:
    client = public_client(tmp_path)

    assert submit(client, "x").status_code == 422
    assert submit(client, "x" * 121).status_code == 422
    assert submit(client, "Valid title", notes="n" * 5_001).status_code == 422
    assert list(tmp_path.iterdir()) == []


def test_non_image_upload_is_rejected_and_removed(tmp_path) -> None:
    client = public_client(tmp_path)

    response = client.post(
        "/api/submissions",
        data={"title": "Not an image"},
        files=[("images", ("fake.jpg", b"not actually an image", "image/jpeg"))],
    )

    assert response.status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_empty_image_is_rejected(tmp_path) -> None:
    client = public_client(tmp_path)

    response = client.post(
        "/api/submissions",
        data={"title": "Empty image"},
        files=[("images", ("empty.jpg", b"", "image/jpeg"))],
    )

    assert response.status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_more_than_twenty_images_is_rejected(tmp_path) -> None:
    client = public_client(tmp_path)

    response = client.post(
        "/api/submissions",
        data={"title": "Too many"},
        files=[
            ("images", (f"{index}.jpg", image_bytes(), "image/jpeg"))
            for index in range(21)
        ],
    )

    assert response.status_code == 422
    assert list(tmp_path.iterdir()) == []


# --- admin surface: must fail closed -------------------------------------


def test_admin_routes_reject_anonymous_callers(tmp_path) -> None:
    client = public_client(tmp_path)
    submission = submit(client).json()

    assert client.get("/admin/api/session").status_code == 403
    assert client.get("/admin/api/submissions").status_code == 403
    assert (
        client.get(
            f"/admin/api/submissions/{submission['id']}/images/"
            f"{submission['images'][0]['filename']}"
        ).status_code
        == 403
    )
    assert client.delete(f"/admin/api/submissions/{submission['id']}").status_code == 403


def test_admin_routes_accept_the_access_identity(tmp_path) -> None:
    client = admin_client(tmp_path)

    session = client.get("/admin/api/session")
    assert session.status_code == 200
    assert session.json() == {"authenticated": True, "email": ADMIN_EMAIL}


def test_review_queue_flow(tmp_path) -> None:
    public = public_client(tmp_path)
    created = public.post(
        "/api/submissions",
        data={"title": "Test recipe", "notes": "Handwritten card, front and back"},
        files=[
            ("images", ("front.jpg", image_bytes("tomato"), "image/jpeg")),
            ("images", ("back.jpg", image_bytes("gold"), "image/jpeg")),
        ],
    )
    assert created.status_code == 201, created.text
    submission = created.json()
    assert len(submission["images"]) == 2

    reviewer = admin_client(tmp_path)
    queue = reviewer.get("/admin/api/submissions")
    assert queue.status_code == 200
    listed = queue.json()["submissions"][0]
    assert listed["title"] == "Test recipe"
    assert listed["images"][0]["url"].startswith("/admin/api/submissions/")

    image = reviewer.get(listed["images"][0]["url"])
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/jpeg"

    removed_image = reviewer.delete(listed["images"][0]["url"])
    assert removed_image.status_code == 200
    assert len(removed_image.json()["images"]) == 1

    removed_submission = reviewer.delete(f"/admin/api/submissions/{submission['id']}")
    assert removed_submission.status_code == 204
    assert reviewer.get("/admin/api/submissions").json()["submissions"] == []


def test_unknown_or_malformed_submission_is_404(tmp_path) -> None:
    client = admin_client(tmp_path)

    assert client.delete("/admin/api/submissions/" + "0" * 32).status_code == 404
    assert client.delete("/admin/api/submissions/not-a-valid-id").status_code == 404
