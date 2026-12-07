from __future__ import annotations

from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter

from upload_service.app import Settings, create_app


ORIGIN = "https://cook.perezdev.com"
LAN_ORIGIN = "https://cookbook.home.arpa"
ADMIN_EMAIL = "gabby@example.com"
RECIPE_LINK = "https://www.budgetbytes.com/french-onion-chicken/"


def image_bytes(color: str = "tomato") -> bytes:
    output = BytesIO()
    Image.new("RGB", (32, 24), color=color).save(output, format="JPEG")
    return output.getvalue()


def pdf_bytes(pages: int = 2) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def photo(name: str = "front.jpg", color: str = "tomato"):
    return ("files", (name, image_bytes(color), "image/jpeg"))


def document(name: str = "recipe.pdf", pages: int = 2):
    return ("files", (name, pdf_bytes(pages), "application/pdf"))


def public_client(tmp_path, **overrides) -> TestClient:
    """A visitor with no identity at all — just a browser origin."""
    settings = Settings(
        upload_root=tmp_path,
        allowed_origins=(ORIGIN, LAN_ORIGIN),
        **overrides,
    )
    return TestClient(create_app(settings), base_url=ORIGIN, headers={"Origin": ORIGIN})


def identified_client(tmp_path, email: str, **overrides) -> TestClient:
    """A caller who arrived through Cloudflare Access as `email`."""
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
            "Cf-Access-Authenticated-User-Email": email,
            "Cf-Access-User-Id": "user-123",
        },
    )


def admin_client(tmp_path, **overrides) -> TestClient:
    """A reviewer who arrived through Cloudflare Access."""
    return identified_client(tmp_path, ADMIN_EMAIL, **overrides)


def submit(client: TestClient, title: str = "Test recipe", files=None, **data):
    if files is None:
        files = [photo()]
    return client.post("/api/submissions", data={"title": title, **data}, files=files)


# --- public surface -------------------------------------------------------


def test_anyone_can_submit_without_signing_in(tmp_path) -> None:
    client = public_client(tmp_path)

    response = submit(client, "Grandma's apple pie", notes="Front and back")

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["title"] == "Grandma's apple pie"
    assert len(body["files"]) == 1
    assert body["files"][0]["kind"] == "image"


def test_receipt_exposes_no_private_urls(tmp_path) -> None:
    client = public_client(tmp_path)

    response = submit(client)

    assert response.status_code == 201
    assert "url" not in response.json()["files"][0]
    assert "/admin" not in response.text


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
        files=[photo("a.jpg")],
        headers={"Origin": "https://evil.example.com"},
    )

    assert response.status_code == 403
    assert list(tmp_path.iterdir()) == []


def test_lan_origin_is_allowed(tmp_path) -> None:
    client = public_client(tmp_path)

    response = client.post(
        "/api/submissions",
        data={"title": "Via the LAN portal"},
        files=[photo("a.jpg")],
        headers={"Origin": LAN_ORIGIN},
    )

    assert response.status_code == 201, response.text


def test_repeat_submissions_are_rate_limited(tmp_path) -> None:
    client = public_client(
        tmp_path, submissions_per_window=2, rate_limit_window_seconds=600
    )

    assert submit(client, "First").status_code == 201
    assert submit(client, "Second").status_code == 201

    blocked = submit(client, "Third")
    assert blocked.status_code == 429
    assert "Too many submissions" in blocked.json()["detail"]


# --- what a submission may carry ------------------------------------------


def test_a_pdf_can_be_submitted_instead_of_photos(tmp_path) -> None:
    client = public_client(tmp_path)

    response = submit(client, "French Onion Chicken", files=[document(pages=3)])

    assert response.status_code == 201, response.text
    stored = response.json()["files"][0]
    assert stored["kind"] == "document"
    assert stored["content_type"] == "application/pdf"
    assert stored["pages"] == 3
    assert stored["original_name"] == "recipe.pdf"
    assert (tmp_path / response.json()["id"] / stored["filename"]).is_file()


def test_photos_and_a_pdf_can_be_mixed(tmp_path) -> None:
    client = public_client(tmp_path)

    response = submit(
        client,
        "Mixed batch",
        files=[photo("card-front.jpg"), document("printed.pdf"), photo("card-back.jpg")],
    )

    assert response.status_code == 201, response.text
    kinds = [item["kind"] for item in response.json()["files"]]
    assert kinds == ["image", "document", "image"]


def test_a_link_alone_is_enough(tmp_path) -> None:
    client = public_client(tmp_path)

    response = submit(client, "From the web", files=[], source_url=RECIPE_LINK)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["files"] == []
    assert body["source_url"] == RECIPE_LINK


def test_a_submission_needs_files_or_a_link(tmp_path) -> None:
    client = public_client(tmp_path)

    response = submit(client, "Nothing attached", files=[])

    assert response.status_code == 422
    assert "recipe link" in response.json()["detail"]
    assert list(tmp_path.iterdir()) == []


def test_a_link_must_be_an_http_url(tmp_path) -> None:
    client = public_client(tmp_path)

    for bad in ("javascript:alert(1)", "ftp://example.com/x", "not a url", "//evil.com"):
        response = submit(client, "Bad link", files=[], source_url=bad)
        assert response.status_code == 422, bad
        assert "full http" in response.json()["detail"], bad

    assert list(tmp_path.iterdir()) == []


def test_a_broken_pdf_is_rejected_and_removed(tmp_path) -> None:
    client = public_client(tmp_path)

    response = client.post(
        "/api/submissions",
        data={"title": "Corrupt"},
        files=[
            ("files", ("broken.pdf", b"%PDF-1.4\nthis is not a pdf", "application/pdf"))
        ],
    )

    assert response.status_code == 415
    assert list(tmp_path.iterdir()) == []


def test_a_non_image_non_pdf_is_rejected(tmp_path) -> None:
    client = public_client(tmp_path)

    response = client.post(
        "/api/submissions",
        data={"title": "Neither"},
        files=[("files", ("notes.txt", b"just some text", "text/plain"))],
    )

    assert response.status_code == 415
    assert "PDF" in response.json()["detail"]
    assert list(tmp_path.iterdir()) == []


def test_title_and_notes_are_validated(tmp_path) -> None:
    client = public_client(tmp_path)

    assert submit(client, "x").status_code == 422
    assert submit(client, "x" * 121).status_code == 422
    assert submit(client, "Valid title", notes="n" * 5_001).status_code == 422
    assert list(tmp_path.iterdir()) == []


def test_empty_image_is_rejected(tmp_path) -> None:
    client = public_client(tmp_path)

    response = client.post(
        "/api/submissions",
        data={"title": "Empty image"},
        files=[("files", ("empty.jpg", b"", "image/jpeg"))],
    )

    assert response.status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_more_than_twenty_files_is_rejected(tmp_path) -> None:
    client = public_client(tmp_path)

    response = client.post(
        "/api/submissions",
        data={"title": "Too many"},
        files=[photo(f"{index}.jpg") for index in range(21)],
    )

    assert response.status_code == 422
    assert list(tmp_path.iterdir()) == []


# --- gating who may submit ------------------------------------------------


def test_submitting_is_open_when_no_allowlist_is_configured(tmp_path) -> None:
    client = public_client(tmp_path)

    assert submit(client, "Anyone with the link").status_code == 201


def test_an_allowlist_refuses_a_caller_with_no_identity(tmp_path) -> None:
    client = public_client(tmp_path, submitter_allowlist=(ADMIN_EMAIL,))

    response = submit(client, "Anonymous")

    assert response.status_code == 403
    assert "invited" in response.json()["detail"]
    assert list(tmp_path.iterdir()) == []


def test_an_allowlist_refuses_an_uninvited_identity(tmp_path) -> None:
    client = identified_client(
        tmp_path, "stranger@example.com", submitter_allowlist=(ADMIN_EMAIL,)
    )

    assert submit(client, "Stranger").status_code == 403
    assert list(tmp_path.iterdir()) == []


def test_an_allowlist_admits_an_invited_identity(tmp_path) -> None:
    client = identified_client(tmp_path, "aunt@example.com", submitter_allowlist=("aunt@example.com",))

    assert submit(client, "Aunt's casserole").status_code == 201


def test_an_allowlist_ignores_email_case(tmp_path) -> None:
    client = identified_client(
        tmp_path, "Aunt@Example.COM", submitter_allowlist=("aunt@example.com",)
    )

    assert submit(client, "Shouty address").status_code == 201


def test_the_queue_records_who_submitted(tmp_path) -> None:
    family = identified_client(
        tmp_path, "aunt@example.com", submitter_allowlist=("aunt@example.com",)
    )
    assert submit(family, "Aunt's casserole").status_code == 201

    listed = (
        admin_client(tmp_path).get("/admin/api/submissions").json()["submissions"][0]
    )
    assert listed["submitted_by"] == "aunt@example.com"


# --- admin surface: must fail closed -------------------------------------


def test_admin_routes_reject_anonymous_callers(tmp_path) -> None:
    client = public_client(tmp_path)
    submission = submit(client).json()
    stored = submission["files"][0]

    assert client.get("/admin/api/session").status_code == 403
    assert client.get("/admin/api/submissions").status_code == 403
    assert (
        client.get(
            f"/admin/api/submissions/{submission['id']}/files/{stored['filename']}"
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
        data={
            "title": "Test recipe",
            "notes": "Handwritten card, front and back",
            "source_url": RECIPE_LINK,
        },
        files=[photo("front.jpg", "tomato"), document("printed.pdf"), photo("back.jpg", "gold")],
    )
    assert created.status_code == 201, created.text
    submission = created.json()
    assert len(submission["files"]) == 3

    reviewer = admin_client(tmp_path)
    queue = reviewer.get("/admin/api/submissions")
    assert queue.status_code == 200
    listed = queue.json()["submissions"][0]
    assert listed["title"] == "Test recipe"
    assert listed["source_url"] == RECIPE_LINK
    assert listed["files"][0]["url"].startswith("/admin/api/submissions/")

    image = reviewer.get(listed["files"][0]["url"])
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/jpeg"

    pdf = reviewer.get(listed["files"][1]["url"])
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["x-content-type-options"] == "nosniff"
    assert pdf.headers["content-security-policy"] == "sandbox"
    assert pdf.content.startswith(b"%PDF-")

    removed = reviewer.delete(listed["files"][0]["url"])
    assert removed.status_code == 200
    assert len(removed.json()["files"]) == 2

    assert reviewer.delete(f"/admin/api/submissions/{submission['id']}").status_code == 204
    assert reviewer.get("/admin/api/submissions").json()["submissions"] == []


def test_unknown_or_malformed_submission_is_404(tmp_path) -> None:
    client = admin_client(tmp_path)

    assert client.delete("/admin/api/submissions/" + "0" * 32).status_code == 404
    assert client.delete("/admin/api/submissions/not-a-valid-id").status_code == 404
    assert (
        client.get(
            "/admin/api/submissions/" + "0" * 32 + "/files/whatever.pdf"
        ).status_code
        == 404
    )
