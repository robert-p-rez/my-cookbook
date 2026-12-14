from __future__ import annotations

import json
from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter

from upload_service.app import SUBMITTER_COOKIE, Settings, create_app
from upload_service.tests.github_stub import serve_stub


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


def lan_client(tmp_path, **overrides) -> TestClient:
    """Someone indoors: no identity of their own, but the listener they arrived
    on — published on loopback only, reached solely by the LAN portal — says
    they are on the house network. This is the header nginx sets from the
    listening port, not one a client can send."""
    settings = Settings(
        upload_root=tmp_path,
        allowed_origins=(ORIGIN, LAN_ORIGIN),
        **overrides,
    )
    return TestClient(
        create_app(settings),
        base_url=ORIGIN,
        headers={"Origin": ORIGIN, "X-Ingress": "lan"},
    )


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


# The name is optional: the card usually carries its own, and the reviewer sees
# whatever the parser read off it. Nothing here may come back blank.


def test_a_submission_without_a_recipe_name_is_accepted(tmp_path) -> None:
    client = public_client(tmp_path)

    response = client.post(
        "/api/submissions", data={"notes": "Front of the card"}, files=[photo("nanas-scones.jpg")]
    )

    assert response.status_code == 201, response.text
    assert response.json()["title"] == "Nanas scones"
    (manifest_path,) = tmp_path.glob("*/manifest.json")
    assert json.loads(manifest_path.read_text())["title"] == ""


def test_an_unnamed_submission_is_named_from_its_link(tmp_path) -> None:
    client = public_client(tmp_path)

    response = client.post("/api/submissions", data={"source_url": RECIPE_LINK})

    assert response.status_code == 201, response.text
    assert response.json()["title"] == "French onion chicken"


def test_an_unnamed_submission_with_nothing_to_name_it_says_so(tmp_path) -> None:
    client = public_client(tmp_path)

    response = client.post("/api/submissions", data={}, files=[photo("front.jpg")])

    assert response.status_code == 201, response.text
    assert response.json()["title"] == "Untitled recipe"


def test_a_named_submission_still_has_to_be_usable(tmp_path) -> None:
    response = submit(public_client(tmp_path), "x")

    assert response.status_code == 422


def test_the_queue_names_an_unnamed_submission_from_its_draft(tmp_path) -> None:
    client = public_client(tmp_path)
    receipt = client.post("/api/submissions", data={}, files=[photo("front.jpg")]).json()
    draft = tmp_path / receipt["id"] / "generation"
    draft.mkdir()
    (draft / "recipe.md").write_text(
        '---\ntitle: "Skillet cornbread"\ntags: []\n---\n\n# Skillet cornbread\n', encoding="utf-8"
    )

    (item,) = admin_client(tmp_path).get("/admin/api/submissions").json()["submissions"]

    assert item["generation"] == {
        "status": "ready",
        "url": f"/admin/api/submissions/{receipt['id']}/recipe.md",
        "title": "Skillet cornbread",
    }
    assert item["title"] == "Skillet cornbread"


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
    assert 1 <= int(blocked.headers["Retry-After"]) <= 600
    assert "minute" in blocked.json()["detail"]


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
    assert listed["submitter_guid"]


def test_require_identity_turns_away_anonymous_callers(tmp_path) -> None:
    client = public_client(tmp_path, require_identity=True)

    response = submit(client, "Anonymous")

    assert response.status_code == 403
    assert "confirm your email" in response.json()["detail"]
    assert list(tmp_path.iterdir()) == []


def test_require_identity_still_admits_a_validated_caller(tmp_path) -> None:
    client = identified_client(tmp_path, "uncle@example.com", require_identity=True)

    assert submit(client, "Uncle's ribs").status_code == 201


def test_a_new_identity_does_not_need_pre_approval(tmp_path) -> None:
    """The model is 'validate then attribute', not 'apply and wait'."""
    client = identified_client(tmp_path, "someone-new@example.com", require_identity=True)

    assert submit(client, "First ever").status_code == 201


# --- the GUID token -------------------------------------------------------


def test_a_submission_mints_a_guid_and_hands_it_back(tmp_path) -> None:
    created = submit(identified_client(tmp_path, "aunt@example.com"), "Minted")

    guid = created.cookies.get(SUBMITTER_COOKIE)
    assert guid and len(guid) == 32

    submitters = (
        admin_client(tmp_path).get("/admin/api/submitters").json()["submitters"]
    )
    assert [item["email"] for item in submitters] == ["aunt@example.com"]
    assert submitters[0]["guid"] == guid
    assert submitters[0]["submissions"] == [created.json()["id"]]
    assert submitters[0]["status"] == "active"


def test_the_same_address_keeps_one_guid(tmp_path) -> None:
    client = identified_client(tmp_path, "aunt@example.com")

    first = submit(client, "One").cookies.get(SUBMITTER_COOKIE)
    second = submit(client, "Two").cookies.get(SUBMITTER_COOKIE)

    assert first == second


def test_the_guid_keeps_someone_identified_without_the_header(tmp_path) -> None:
    """The cookie is the token: a later visit with no Cloudflare identity at all
    still gets attributed."""
    guid = submit(identified_client(tmp_path, "aunt@example.com"), "First").cookies.get(
        SUBMITTER_COOKIE
    )
    assert guid

    later = public_client(tmp_path)
    later.cookies.set(SUBMITTER_COOKIE, guid)
    assert later.post("/api/submissions", data={"title": "Second"}, files=[photo()]).status_code == 201

    listed = admin_client(tmp_path).get("/admin/api/submissions").json()["submissions"]
    assert {item["submitted_by"] for item in listed} == {"aunt@example.com"}


def test_submitter_status_reports_who_you_are(tmp_path) -> None:
    anonymous = public_client(tmp_path).get("/api/submitter").json()
    assert anonymous["identified"] is False
    assert anonymous["status"] == "anonymous"

    known = identified_client(tmp_path, "Aunt@Example.com").get("/api/submitter").json()
    assert known["identified"] is True
    assert known["email"] == "aunt@example.com"
    assert known["status"] == "new"
    assert known["via"] == "cloudflare"


# --- denying after the fact -----------------------------------------------


def test_submitter_routes_are_admin_only(tmp_path) -> None:
    client = public_client(tmp_path)

    assert client.get("/admin/api/submitters").status_code == 401
    assert client.post("/admin/api/submitters/" + "0" * 32 + "/deny").status_code == 401
    assert client.post("/admin/api/submitters/" + "0" * 32 + "/allow").status_code == 401


def test_denying_someone_deletes_everything_they_sent(tmp_path) -> None:
    family = identified_client(tmp_path, "spammer@example.com")
    submit(family, "One")
    guid = submit(family, "Two").cookies.get(SUBMITTER_COOKIE)
    assert len(list(tmp_path.glob("*/manifest.json"))) == 2

    reviewer = admin_client(tmp_path)
    body = reviewer.post(f"/admin/api/submitters/{guid}/deny").json()

    assert len(body["deleted"]) == 2
    assert body["submitter"]["status"] == "denied"
    assert list(tmp_path.glob("*/manifest.json")) == []
    assert reviewer.get("/admin/api/submissions").json()["submissions"] == []


def test_a_denied_address_cannot_submit_again(tmp_path) -> None:
    family = identified_client(tmp_path, "spammer@example.com")
    guid = submit(family, "One").cookies.get(SUBMITTER_COOKIE)
    assert guid
    admin_client(tmp_path).post(f"/admin/api/submitters/{guid}/deny")

    # Coming back through Cloudflare with the same address is refused...
    refused = submit(family, "Again")
    assert refused.status_code == 403
    assert "no longer permitted" in refused.json()["detail"]

    # ...and so is coming back on the old cookie alone.
    later = public_client(tmp_path)
    later.cookies.set(SUBMITTER_COOKIE, guid)
    assert (
        later.post(
            "/api/submissions", data={"title": "Again"}, files=[photo()]
        ).status_code
        == 403
    )


def test_allowing_someone_again_lifts_the_block(tmp_path) -> None:
    family = identified_client(tmp_path, "sorry@example.com")
    guid = submit(family, "One").cookies.get(SUBMITTER_COOKIE)

    reviewer = admin_client(tmp_path)
    reviewer.post(f"/admin/api/submitters/{guid}/deny")
    assert submit(family, "Blocked").status_code == 403

    reviewer.post(f"/admin/api/submitters/{guid}/allow")
    assert submit(family, "Welcome back").status_code == 201


def test_denying_an_unknown_submitter_is_404(tmp_path) -> None:
    client = admin_client(tmp_path)

    assert client.post("/admin/api/submitters/" + "0" * 32 + "/deny").status_code == 404
    assert client.post("/admin/api/submitters/" + "0" * 32 + "/allow").status_code == 404


def test_deleting_one_submission_unlinks_it_from_its_submitter(tmp_path) -> None:
    family = identified_client(tmp_path, "aunt@example.com")
    first = submit(family, "Keep")
    second = submit(family, "Drop")
    guid = second.cookies.get(SUBMITTER_COOKIE)

    reviewer = admin_client(tmp_path)
    assert reviewer.delete(f"/admin/api/submissions/{second.json()['id']}").status_code == 204

    record = reviewer.get("/admin/api/submitters").json()["submitters"][0]
    assert record["guid"] == guid
    assert record["submissions"] == [first.json()["id"]]


# --- personal links: no Cloudflare round-trip at all ----------------------


def test_a_personal_link_identifies_the_caller(tmp_path) -> None:
    guid = submit(identified_client(tmp_path, "aunt@example.com"), "First").cookies.get(
        SUBMITTER_COOKIE
    )
    assert guid

    who = public_client(tmp_path).get(f"/api/submitter?k={guid}")

    assert who.status_code == 200
    assert who.json()["email"] == "aunt@example.com"
    assert who.json()["via"] == "link"
    # Opening the link plants the cookie, so the parameter is not needed again.
    assert who.cookies.get(SUBMITTER_COOKIE) == guid


def test_a_personal_link_can_submit(tmp_path) -> None:
    guid = submit(identified_client(tmp_path, "aunt@example.com"), "First").cookies.get(
        SUBMITTER_COOKIE
    )
    assert guid

    response = public_client(tmp_path).post(
        f"/api/submissions?k={guid}", data={"title": "Via my link"}, files=[photo()]
    )

    assert response.status_code == 201, response.text
    listed = admin_client(tmp_path).get("/admin/api/submissions").json()["submissions"]
    assert {item["submitted_by"] for item in listed} == {"aunt@example.com"}


def test_a_personal_link_satisfies_required_identity(tmp_path) -> None:
    guid = submit(
        identified_client(tmp_path, "aunt@example.com", require_identity=True), "First"
    ).cookies.get(SUBMITTER_COOKIE)
    assert guid

    client = public_client(tmp_path, require_identity=True)
    assert (
        client.post(
            f"/api/submissions?k={guid}", data={"title": "Link in"}, files=[photo()]
        ).status_code
        == 201
    )

    # The link plants a cookie, so this same client is now identified and stays
    # so. A client that has neither link nor cookie is the one to refuse.
    stranger = public_client(tmp_path, require_identity=True)
    assert (
        stranger.post(
            "/api/submissions", data={"title": "No link"}, files=[photo()]
        ).status_code
        == 403
    )
    assert client.get("/api/submitter").json()["via"] == "cookie"


def test_a_denied_personal_link_stops_working(tmp_path) -> None:
    guid = submit(identified_client(tmp_path, "spammer@example.com"), "One").cookies.get(
        SUBMITTER_COOKIE
    )
    assert guid
    admin_client(tmp_path).post(f"/admin/api/submitters/{guid}/deny")

    response = public_client(tmp_path).post(
        f"/api/submissions?k={guid}", data={"title": "Again"}, files=[photo()]
    )

    assert response.status_code == 403
    assert "no longer permitted" in response.json()["detail"]


def test_an_unknown_personal_link_is_treated_as_anonymous(tmp_path) -> None:
    client = public_client(tmp_path, require_identity=True)
    unknown = "0" * 32

    assert client.get(f"/api/submitter?k={unknown}").json()["identified"] is False
    assert (
        client.post(
            f"/api/submissions?k={unknown}", data={"title": "Nobody"}, files=[photo()]
        ).status_code
        == 403
    )


# --- the house door: indoors is the credential ----------------------------


def test_the_lan_door_identifies_you_as_home(tmp_path) -> None:
    who = lan_client(tmp_path).get("/api/submitter").json()

    assert who["identified"] is True
    assert who["email"] == "home@local"
    assert who["via"] == "lan"


def test_the_lan_door_satisfies_required_identity(tmp_path) -> None:
    client = lan_client(tmp_path, require_identity=True)

    response = submit(client, "From the kitchen")

    assert response.status_code == 201, response.text
    listed = admin_client(tmp_path).get("/admin/api/submissions").json()["submissions"][0]
    assert listed["submitted_by"] == "home@local"


def test_the_public_door_is_still_a_stranger(tmp_path) -> None:
    """Spelled out because this is the whole security boundary: the same
    request without the LAN marker gets nothing."""
    client = public_client(tmp_path, require_identity=True)

    assert client.get("/api/submitter").json()["identified"] is False
    assert submit(client, "From outside").status_code == 403


def test_a_personal_identity_beats_the_lan_default(tmp_path) -> None:
    guid = submit(identified_client(tmp_path, "aunt@example.com"), "First").cookies.get(
        SUBMITTER_COOKIE
    )
    assert guid

    who = lan_client(tmp_path).get(f"/api/submitter?k={guid}").json()

    assert who["email"] == "aunt@example.com"
    assert who["via"] == "link"


def test_denying_home_stops_lan_submissions(tmp_path) -> None:
    client = lan_client(tmp_path)
    assert submit(client, "First").status_code == 201

    reviewer = admin_client(tmp_path)
    guid = reviewer.get("/admin/api/submitters").json()["submitters"][0]["guid"]
    reviewer.post(f"/admin/api/submitters/{guid}/deny")

    assert submit(client, "Again").status_code == 403


# --- admin surface: must fail closed -------------------------------------


def test_admin_routes_reject_anonymous_callers(tmp_path) -> None:
    client = public_client(tmp_path)
    submission = submit(client).json()
    stored = submission["files"][0]

    assert client.get("/admin/api/session").status_code == 401
    assert client.get("/admin/api/submissions").status_code == 401
    assert (
        client.get(
            f"/admin/api/submissions/{submission['id']}/files/{stored['filename']}"
        ).status_code
        == 401
    )
    assert client.delete(f"/admin/api/submissions/{submission['id']}").status_code == 401


def test_admin_routes_accept_the_access_identity(tmp_path) -> None:
    client = admin_client(tmp_path)

    session = client.get("/admin/api/session")
    assert session.status_code == 200
    assert session.json() == {
        "authenticated": True,
        "email": ADMIN_EMAIL,
        "can_publish": False,
        "publish_ready": False,
    }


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


# --- previewing and publishing a reviewed draft ---------------------------

PUBLISHER_EMAIL = "robertjasonperez@gmail.com"

PUBLISH_INDEXES = {
    "docs/recipes/baking/index.md": """---
title: Baking & Sweets
---

# Baking & Sweets

<div class="cb-link-list">
  <a href="apple_muffins/">Apple Muffins</a>
</div>
""",
    "docs/recipes/mains/index.md": """---
title: Weeknight Mains
---

# Weeknight Mains

<div class="cb-link-list">
  <a href="chili/">Easy Homemade Chili</a>
</div>
""",
    "docs/recipes/apps/index.md": """---
title: Apps & Sides
---

# Apps & Sides

<div class="cb-link-list">
  <a href="rad_salad/">Rad Salad</a>
</div>
""",
    "docs/recipes/index.md": """---
title: Browse Recipes
---

# Browse Recipes

<div class="cb-link-list">
  <a href="baking/">Baking &amp; Sweets · 1 recipes</a>
  <a href="mains/">Weeknight Mains · 1 recipes</a>
  <a href="apps/">Apps &amp; Sides · 1 recipes</a>
  <a href="../tags/">Browse by Tag</a>
</div>
""",
}

DRAFT = """---
title: "Oat Milk Chocolate Pudding"
tags: ["dessert", "chocolate"]
---

# Oat Milk Chocolate Pudding

## Ingredients

- 1 cup oat milk
- 2 tablespoons cocoa

## Instructions

1. Stir everything together.
2. Chill until set.
"""


def ready_draft(tmp_path, title: str = "Pudding card") -> dict:
    """A submission whose automatic draft is finished."""
    receipt = submit(public_client(tmp_path), title=title).json()
    generation = tmp_path / receipt["id"] / "generation"
    generation.mkdir(parents=True)
    (generation / "recipe.md").write_text(DRAFT, encoding="utf-8")
    return receipt


def owner_client(tmp_path, api: str | None = None, **overrides):
    settings = {
        "publish_admin": PUBLISHER_EMAIL,
        "github_token": "test-token" if api else "",
    }
    if api:
        settings["github_api_base"] = api
    settings.update(overrides)
    return identified_client(tmp_path, PUBLISHER_EMAIL, **settings)


def test_session_tells_the_owner_they_can_publish(tmp_path) -> None:
    owner = owner_client(tmp_path)
    session = owner.get("/admin/api/session").json()

    assert session["can_publish"] is True
    assert session["publish_ready"] is False
    assert session["email"] == PUBLISHER_EMAIL


def test_preview_requires_admin_identity(tmp_path) -> None:
    receipt = ready_draft(tmp_path)

    response = public_client(tmp_path).get(
        f"/admin/api/submissions/{receipt['id']}/preview"
    )

    assert response.status_code == 401


def test_preview_renders_the_draft_and_blocks_active_content(tmp_path) -> None:
    receipt = ready_draft(tmp_path)
    draft = tmp_path / receipt["id"] / "generation" / "recipe.md"
    draft.write_text(DRAFT + "\n- <script>alert(1)</script>\n", encoding="utf-8")

    response = admin_client(tmp_path).get(
        f"/admin/api/submissions/{receipt['id']}/preview"
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert "Oat Milk Chocolate Pudding" in response.text
    assert "<li>1 cup oat milk</li>" in response.text
    assert "<script>alert(1)</script>" not in response.text
    assert "&lt;script&gt;" in response.text


def test_preview_is_404_when_no_draft_exists(tmp_path) -> None:
    receipt = submit(public_client(tmp_path)).json()

    response = admin_client(tmp_path).get(
        f"/admin/api/submissions/{receipt['id']}/preview"
    )

    assert response.status_code == 404


def test_publish_rejects_anonymous_and_other_admin_callers(tmp_path) -> None:
    receipt = ready_draft(tmp_path)
    with serve_stub(PUBLISH_INDEXES) as (state, api):
        body = {"category": "baking"}

        anonymous = public_client(tmp_path).post(
            f"/admin/api/submissions/{receipt['id']}/publish", json=body
        )
        other_admin = identified_client(
            tmp_path, ADMIN_EMAIL, publish_admin=PUBLISHER_EMAIL, github_token="t",
            github_api_base=api,
        ).post(f"/admin/api/submissions/{receipt['id']}/publish", json=body)

    assert anonymous.status_code == 401
    assert other_admin.status_code == 403
    assert "owner" in other_admin.json()["detail"].lower()
    assert state.requests == []


def test_publish_needs_a_configured_token(tmp_path) -> None:
    receipt = ready_draft(tmp_path)

    response = owner_client(tmp_path).post(
        f"/admin/api/submissions/{receipt['id']}/publish", json={"category": "baking"}
    )

    assert response.status_code == 503
    assert "GitHub token" in response.json()["detail"]


def test_publish_requires_a_usable_category_and_a_draft(tmp_path) -> None:
    receipt = ready_draft(tmp_path)
    with serve_stub(PUBLISH_INDEXES) as (state, api):
        owner = owner_client(tmp_path, api)
        invalid = owner.post(
            f"/admin/api/submissions/{receipt['id']}/publish", json={"category": "dessert"}
        )
        blank = submit(public_client(tmp_path)).json()
        missing = owner.post(
            f"/admin/api/submissions/{blank['id']}/publish", json={"category": "baking"}
        )

    assert invalid.status_code == 422
    assert missing.status_code == 409
    assert state.requests == []


def test_publish_rejects_a_cross_site_caller(tmp_path) -> None:
    receipt = ready_draft(tmp_path)
    with serve_stub(PUBLISH_INDEXES) as (state, api):
        owner = owner_client(tmp_path, api)
        owner.headers.update({"Origin": "https://evil.example"})
        response = owner.post(
            f"/admin/api/submissions/{receipt['id']}/publish", json={"category": "baking"}
        )

    assert response.status_code == 403
    assert state.requests == []


def test_publishing_commits_the_draft_and_records_it_on_the_submission(tmp_path) -> None:
    receipt = ready_draft(tmp_path)
    with serve_stub(PUBLISH_INDEXES) as (state, api):
        owner = owner_client(tmp_path, api)
        response = owner.post(
            f"/admin/api/submissions/{receipt['id']}/publish", json={"category": "baking"}
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["path"] == "docs/recipes/baking/oat_milk_chocolate_pudding.md"
        assert body["url"] == "/recipes/baking/oat_milk_chocolate_pudding/"
        assert len(body["commit"]) == 40
        assert state.ref == body["commit"]
        assert state.files["docs/recipes/baking/oat_milk_chocolate_pudding.md"] == DRAFT
        assert "Oat Milk Chocolate Pudding" in state.files["docs/recipes/baking/index.md"]
        assert "Baking &amp; Sweets · 2 recipes" in state.files["docs/recipes/index.md"]

        queued = owner.get("/admin/api/submissions").json()["submissions"][0]
        publication = queued["publication"]
        assert publication["commit"] == body["commit"]
        assert publication["published_by"] == PUBLISHER_EMAIL
        assert publication["category"] == "baking"
        assert publication["url"] == "/recipes/baking/oat_milk_chocolate_pudding/"

        again = owner.post(
            f"/admin/api/submissions/{receipt['id']}/publish", json={"category": "baking"}
        )
        assert again.status_code == 409
        assert len(state.commits) == 2  # initial plus the one publish


def test_publish_reports_a_github_refusal_without_recording_it(tmp_path) -> None:
    receipt = ready_draft(tmp_path)
    with serve_stub(PUBLISH_INDEXES) as (state, api):
        state.refuse = True
        owner = owner_client(tmp_path, api)
        response = owner.post(
            f"/admin/api/submissions/{receipt['id']}/publish", json={"category": "baking"}
        )
        queued = owner.get("/admin/api/submissions").json()["submissions"][0]

    assert response.status_code == 502
    assert "GitHub" in response.json()["detail"]
    assert "publication" not in queued
