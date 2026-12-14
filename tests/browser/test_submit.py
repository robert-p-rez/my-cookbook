import base64
import json
import os
import time
from io import BytesIO

import pytest
from PIL import Image
from playwright.sync_api import expect

from upload_service.tests.test_app import image_bytes, pdf_bytes


def attachment(name, data, mime):
    return {"name": name, "mimeType": mime, "buffer": data}


def test_second_picker_visit_adds_pages_in_order(page, cookbook):
    page.get_by_label("Recipe name").fill("Family pie")
    picker = page.locator("[data-file-input]")
    picker.set_input_files(attachment("front.jpg", image_bytes(), "image/jpeg"))
    picker.set_input_files(attachment("back.pdf", pdf_bytes(), "application/pdf"))
    expect(page.locator("[data-selected-files] li")).to_have_count(2, timeout=1500)
    receipt = send(page)
    stored = json.loads((cookbook / receipt["id"] / "manifest.json").read_text())
    assert [f["original_name"] for f in stored["files"]] == ["front.jpg", "back.pdf"]
    expect(page.locator("[data-selected-files] li")).to_have_count(0)


def test_pages_can_be_reordered_without_reselecting_them(page, cookbook):
    page.set_viewport_size({'width': 320, 'height': 740})
    page.locator('[data-file-input]').set_input_files([
        attachment('back.jpg', image_bytes('blue'), 'image/jpeg'),
        attachment('front.jpg', image_bytes('red'), 'image/jpeg'),
        attachment('notes.pdf', pdf_bytes(), 'application/pdf'),
    ])
    up = page.get_by_role('button', name='Move front.jpg up', exact=True)
    expect(up).to_be_visible(timeout=1500)
    up.focus()
    page.keyboard.press('Enter')
    down = page.get_by_role('button', name='Move front.jpg down', exact=True)
    expect(down).to_be_focused()
    page.get_by_role('button', name='Move back.jpg down', exact=True).click()
    assert page.evaluate('document.documentElement.scrollWidth') <= 320
    receipt = send(page)
    directory = cookbook / receipt['id']
    files = json.loads((directory / 'manifest.json').read_text())['files']
    assert [item['original_name'] for item in files] == ['front.jpg', 'notes.pdf', 'back.jpg']
    assert (directory / files[0]['filename']).read_bytes() == image_bytes('red')


def test_a_submission_without_a_recipe_name_is_never_blocked(page, cookbook):
    name = page.get_by_label("Recipe name")
    assert not name.evaluate("el => el.required"), "the name is still a required field"
    assert name.evaluate("el => el.checkValidity()")
    page.locator("[data-file-input]").set_input_files(
        attachment("nanas-scones.jpg", image_bytes(), "image/jpeg")
    )
    receipt = send(page)
    stored = json.loads((cookbook / receipt["id"] / "manifest.json").read_text())
    assert stored["title"] == ""
    assert receipt["title"] == "Nanas scones"


def test_a_link_with_no_name_is_still_named_in_the_receipt(page, cookbook):
    page.get_by_label("Recipe link").fill("https://example.org/recipes/apple-pie/")
    # The link suggests a name; clearing it must still send, and the receipt
    # still has something to call the submission.
    page.get_by_label("Recipe name").fill("")
    receipt = send(page)
    stored = json.loads((cookbook / receipt["id"] / "manifest.json").read_text())
    assert stored["title"] == "" and stored["files"] == []
    assert receipt["title"] == "Apple pie"


def send(page):
    with page.expect_response(
        lambda r: r.url.endswith("/api/submissions") and r.request.method == "POST"
    ) as sent:
        page.get_by_role("button", name="Send for review").click()
    response = sent.value
    assert response.status == 201, response.text()
    expect(page.locator("[data-upload-status]")).to_have_attribute(
        "data-kind", "success"
    )
    return response.json()


def test_unsupported_phone_photo_is_flagged_without_losing_other_pages(page, cookbook):
    page.locator("[data-file-input]").set_input_files(
        [
            attachment("IMG_0001.HEIC", b"heic example", "image/heic"),
            # Some mobile file providers supply neither an extension nor a MIME type.
            attachment("scan", image_bytes(), "application/octet-stream"),
        ]
    )
    expect(page.locator("[data-file-feedback]")).to_contain_text(
        "IMG_0001.HEIC", timeout=1500
    )
    expect(page.locator("[data-file-feedback]")).to_contain_text("JPEG")
    expect(page.locator("[data-selected-files] li")).to_have_count(1)
    page.get_by_label("Recipe name").fill("Rye bread")
    assert [f["original_name"] for f in send(page)["files"]] == ["scan"]


def test_empty_file_is_reported_at_pick_time_and_good_pages_are_kept(page, cookbook):
    picker = page.locator("[data-file-input]")
    picker.set_input_files(
        [
            attachment("blank.pdf", b"", "application/pdf"),
            attachment("recipe.pdf", pdf_bytes(), "application/pdf"),
        ]
    )
    expect(page.locator("[data-file-feedback]")).to_contain_text(
        "blank.pdf is empty", timeout=1500
    )
    expect(page.locator("[data-selected-files] li")).to_have_count(1)
    page.get_by_label("Recipe name").fill("Apple pie")
    assert [f["original_name"] for f in send(page)["files"]] == ["recipe.pdf"]
    expect(page.locator("[data-file-feedback]")).to_be_empty()


def transfer_file(page, event, name, data, mime):
    return page.locator(".cb-file-picker").evaluate(
        """(el, [type, name, bytes, mime]) => {
      const bag = new DataTransfer();
      bag.items.add(new File([Uint8Array.from(atob(bytes), c => c.charCodeAt(0))], name, {type: mime}));
      const options = {bubbles: true, cancelable: true};
      const e = type === 'drop' ? new DragEvent(type, {...options, dataTransfer: bag})
        : new ClipboardEvent(type, {...options, clipboardData: bag});
      // Firefox constructs its own empty DataTransfer for scripted paste.
      if (type === 'paste' && !e.clipboardData.files.length) e.clipboardData.items.add(bag.files[0]);
      el.dispatchEvent(e);
      return e.defaultPrevented;
    }""",
        [event, name, base64.b64encode(data).decode(), mime],
    )


def test_dropping_a_pdf_appends_it_to_a_picked_photo(page, cookbook):
    page.get_by_label("Recipe name").fill("Pear cake")
    page.locator("[data-file-input]").set_input_files(
        attachment("photo.jpg", image_bytes(), "image/jpeg")
    )
    assert transfer_file(
        page, "drop", "instructions.pdf", pdf_bytes(), "application/pdf"
    ), "file drop navigates away"
    receipt = send(page)
    assert [(f["original_name"], f["kind"]) for f in receipt["files"]] == [
        ("photo.jpg", "image"),
        ("instructions.pdf", "document"),
    ]


def test_paste_accepts_a_clipboard_image_and_leaves_text_paste_alone(page, cookbook):
    page.get_by_label("Recipe name").fill("Pear cake")
    assert transfer_file(page, "paste", "clipping.jpg", image_bytes(), "image/jpeg"), (
        "clipboard image not handled"
    )
    assert page.get_by_label("Notes for the reviewer").evaluate("""el => {
      const data = new DataTransfer();
      data.setData('text/plain', 'Leave to cool');
      const event = new ClipboardEvent('paste', {bubbles: true, cancelable: true, clipboardData: data});
      event.clipboardData.setData('text/plain', 'Leave to cool');
      return el.dispatchEvent(event);
    }"""), "plain text paste was intercepted"
    assert [f["original_name"] for f in send(page)["files"]] == ["clipping.jpg"]


def pick_sizes(page, entries):
    # Use real File objects; repeated Blob parts avoid transfer of megabytes over CDP.
    page.locator("[data-file-input]").evaluate(
        """(el, entries) => {
      const bag = new DataTransfer();
      const mib = new Blob([new Uint8Array(1024 * 1024)]);
      for (const [name, megs, extra] of entries) {
        const parts = Array(megs).fill(mib);
        if (extra) parts.push('x');
        bag.items.add(new File(parts, name));
      }
      el.files = bag.files;
      el.dispatchEvent(new Event('change', {bubbles: true}));
    }""",
        entries,
    )


def test_size_boundaries_are_checked_before_upload(page, cookbook):
    feedback = page.locator("[data-file-feedback]")
    rows = page.locator("[data-selected-files] li")
    pick_sizes(page, [["too-big.jpg", 15, True]])
    expect(feedback).to_contain_text("15 MB photo")
    pick_sizes(page, [["too-big.pdf", 25, True]])
    expect(feedback).to_contain_text("25 MB PDF")
    expect(rows).to_have_count(0)
    pick_sizes(
        page,
        [
            ["a.pdf", 25, False],
            ["b.pdf", 25, False],
            ["c.pdf", 25, False],
            ["d.jpg", 15, False],
        ],
    )
    expect(rows).to_have_count(4)
    expect(feedback).to_be_empty()
    pick_sizes(page, [["one-more.jpg", 0, True]])
    expect(feedback).to_contain_text("exceed the 90 MB total")
    expect(rows).to_have_count(4)
    assert not list(cookbook.glob("*/manifest.json"))


def test_twentieth_file_is_kept_and_can_be_replaced(page, cookbook):
    pick_sizes(page, [[f"page-{n}.jpg", 0, True] for n in range(21)])
    rows = page.locator("[data-selected-files] li")
    expect(rows).to_have_count(20)
    expect(rows.last).to_contain_text("page-19.jpg")
    expect(page.locator("[data-file-feedback]")).to_contain_text("limit is 20 files")
    page.get_by_role("button", name="Remove page-19.jpg", exact=True).click()
    pick_sizes(page, [["replacement.jpg", 0, True]])
    expect(rows).to_have_count(20)
    expect(rows.last).to_contain_text("replacement.jpg")


def test_throttled_file_upload_shows_bytes_moving_before_success(
    page, cookbook, browser_name
):
    if browser_name != "chromium":
        pytest.skip("CDP bandwidth shaping requires Chromium")
    output = BytesIO()
    Image.effect_noise((900, 900), 70).convert("RGB").save(output, "JPEG", quality=90)
    data = output.getvalue()
    picker = page.locator("[data-file-input]")
    picker.set_input_files(attachment("scan.jpg", data, "image/jpeg"))
    page.get_by_label("Recipe name").fill("Slow link")
    cdp = page.context.new_cdp_session(page)
    cdp.send("Network.enable")
    cdp.send(
        "Network.emulateNetworkConditions",
        {
            "offline": False,
            "latency": 30,
            "downloadThroughput": -1,
            "uploadThroughput": 100_000,
        },
    )
    page.get_by_role("button", name="Send for review").click()
    progress = page.get_by_role("progressbar", name="Recipe upload")
    expect(progress).to_be_visible(timeout=1500)
    page.wait_for_function(
        """() => { const p = document.querySelector('[data-upload-progress]');
      return !p.hidden && p.value > 0 && p.value < p.max; }""",
        timeout=8000,
    )
    expect(page.locator("[data-upload-status]")).to_have_attribute(
        "data-kind", "success", timeout=15000
    )
    expect(progress).to_have_count(0)
    (manifest,) = cookbook.glob("*/manifest.json")
    (stored,) = json.loads(manifest.read_text())["files"]
    assert (manifest.parent / stored["filename"]).read_bytes() == data


def test_rejected_image_can_be_replaced_without_reentering_notes(page, cookbook):
    page.get_by_label("Recipe name").fill("Pancakes")
    page.get_by_label("Notes for the reviewer").fill("Keep the pan hot")
    picker = page.locator("[data-file-input]")
    picker.set_input_files(
        [
            attachment("front.jpg", image_bytes(), "image/jpeg"),
            attachment("broken.jpg", b"not an image", "image/jpeg"),
        ]
    )
    with page.expect_response("**/api/submissions") as rejected:
        page.get_by_role("button", name="Send for review").click()
    assert rejected.value.status == 415
    expect(page.locator("[data-upload-status]")).to_contain_text("broken.jpg")
    assert not list(cookbook.glob("*/manifest.json"))
    page.get_by_role("button", name="Remove broken.jpg").click()
    picker.set_input_files(attachment("back.jpg", image_bytes("blue"), "image/jpeg"))
    receipt = send(page)
    stored = json.loads((cookbook / receipt["id"] / "manifest.json").read_text())
    assert stored["notes"] == "Keep the pan hot"
    assert [f["original_name"] for f in stored["files"]] == ["front.jpg", "back.jpg"]


def test_unrecognized_success_response_never_discards_an_entry(page, cookbook):
    page.route(
        "**/api/submissions",
        lambda route: route.fulfill(
            status=200, content_type="text/html", body="<h1>Sign in again</h1>"
        ),
    )
    page.get_by_label("Recipe name").fill("Custard")
    page.locator("[data-file-input]").set_input_files(
        attachment("card.pdf", pdf_bytes(), "application/pdf")
    )
    page.get_by_role("button", name="Send for review").click()
    expect(page.locator("[data-upload-status]")).to_contain_text(
        "No confirmation received"
    )
    expect(page.get_by_label("Recipe name")).to_have_value("Custard")
    expect(page.get_by_role("button", name="Remove card.pdf")).to_be_enabled()
    assert not list(cookbook.glob("*/manifest.json"))


def test_pending_send_cannot_lose_edits_or_queue_a_second_post(page, cookbook):
    captured = []
    page.route("**/api/submissions", lambda route: captured.append(route))
    page.get_by_label("Recipe name").fill("Biscuits")
    page.get_by_label("Notes for the reviewer").fill("Use cold butter")
    page.locator("[data-file-input]").set_input_files(
        attachment("front.jpg", image_bytes(), "image/jpeg")
    )
    with page.expect_request("**/api/submissions"):
        page.get_by_role("button", name="Send for review").click()
    expect(page.get_by_label("Recipe name")).to_be_disabled(timeout=1500)
    expect(page.get_by_label("Notes for the reviewer")).to_be_disabled()
    expect(page.get_by_role("button", name="Remove front.jpg")).to_be_disabled()
    page.locator("[data-upload-form]").evaluate("form => form.requestSubmit()")
    # A drop while uploading must not add a file that will be silently lost on success.
    transfer_file(page, "drop", "later.jpg", image_bytes(), "image/jpeg")
    expect(page.locator("[data-selected-files] li")).to_have_count(1)
    assert len(captured) == 1
    captured[0].abort("failed")
    expect(page.locator("[data-upload-status]")).to_have_attribute("data-kind", "error")
    expect(page.get_by_label("Recipe name")).to_be_enabled()
    expect(page.get_by_label("Notes for the reviewer")).to_have_value("Use cold butter")
    page.unroute("**/api/submissions")
    receipt = send(page)
    assert [f["original_name"] for f in receipt["files"]] == ["front.jpg"]
    assert len(list(cookbook.glob("*/manifest.json"))) == 1


@pytest.mark.parametrize(
    "cookbook",
    [
        {
            "submissions_per_window": 1,
            "rate_limit_window_seconds": int(
                os.getenv("COOKBOOK_TEST_RATE_WINDOW", "3")
            ),
        }
    ],
    indirect=True,
)
def test_retry_after_rate_limit_keeps_the_recipe_in_the_same_tab(page, cookbook):
    page.get_by_label("Recipe name").fill("First recipe")
    page.get_by_label("Recipe link").fill("https://example.org/first")
    send(page)
    page.get_by_label("Recipe name").fill("Recipe worth keeping")
    page.get_by_label("Notes for the reviewer").fill("Fold gently")
    page.locator("[data-file-input]").set_input_files(
        attachment("card.jpg", image_bytes(), "image/jpeg")
    )
    with page.expect_response("**/api/submissions") as blocked:
        page.get_by_role("button", name="Send for review").click()
    assert blocked.value.status == 429
    wait = int(blocked.value.headers["retry-after"])
    assert wait > 0
    expect(page.locator("[data-upload-status]")).to_contain_text("Try again in")
    time.sleep(wait)  # Exercise the actual cooldown, no clock or response mocks.
    expect(page.get_by_label("Notes for the reviewer")).to_have_value("Fold gently")
    receipt = send(page)
    stored = json.loads((cookbook / receipt["id"] / "manifest.json").read_text())
    assert (stored["title"], stored["notes"]) == ("Recipe worth keeping", "Fold gently")
    assert [f["original_name"] for f in stored["files"]] == ["card.jpg"]
    assert len(list(cookbook.glob("*/manifest.json"))) == 2


def test_phone_shows_both_ways_to_start_and_has_touch_sized_controls(page, cookbook):
    page.set_viewport_size({"width": 390, "height": 844})
    form = page.locator("[data-upload-form]").bounding_box()
    link = page.get_by_label("Recipe link").bounding_box()
    picker = page.locator("[data-file-picker]").bounding_box()
    assert link["height"] >= 44 and link["width"] >= form["width"] - 2
    assert picker["y"] + picker["height"] <= 844, "one way to start was below the fold"
    page.set_viewport_size({"width": 320, "height": 568})
    name = "handwritten-" * 10 + "recipe.pdf"
    page.locator("[data-file-input]").set_input_files(
        attachment(name, pdf_bytes(), "application/pdf")
    )
    target = page.get_by_role("button", name=f"Remove {name}")
    assert target.bounding_box()["height"] >= 44
    assert page.evaluate("document.documentElement.scrollWidth") <= 320
    target.click()
    expect(page.locator("[data-file-input]")).to_be_focused()


def test_correct_a_selection_without_starting_over(page, cookbook):
    page.get_by_label("Recipe name").fill("Hot cross buns")
    picker = page.locator("[data-file-input]")
    picker.set_input_files(
        [
            attachment("wrong.jpg", image_bytes(), "image/jpeg"),
            attachment("keep.jpg", image_bytes("blue"), "image/jpeg"),
        ]
    )
    remove = page.get_by_role("button", name="Remove wrong.jpg", exact=True)
    expect(remove).to_be_visible(timeout=1500)
    remove.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("button", name="Remove keep.jpg")).to_be_focused()
    assert [f["original_name"] for f in send(page)["files"]] == ["keep.jpg"]


def test_link_suggests_an_editable_name_without_copying_tracking_data(page, cookbook):
    source = page.get_by_label("Recipe link")
    title = page.get_by_label("Recipe name")
    source.fill(
        "https://example.org/recipes/cr%C3%A8me-br%C3%BBl%C3%A9e/?ref=private#method"
    )
    expect(title).to_have_value("Crème brûlée", timeout=1500)
    source.fill("https://example.org/potato-soup.html")
    expect(title).to_have_value("Potato soup")
    title.fill("Gabby’s potato soup")
    source.fill("https://example.org/potato-soup-v2")
    expect(title).to_have_value("Gabby’s potato soup")
    assert send(page)["title"] == "Gabby’s potato soup"
    source.fill("https://example.org/chicken-pie/")
    expect(title).to_have_value("Chicken pie")
    source.fill("https://example.org/?recipe=12345")
    expect(title).to_have_value("")
    source.fill("https://example.org/recipes/8875fee5-1caa-468e-958e-c0ef8578549a/")
    expect(title).to_have_value("")
    source.fill("https://example.org/shortbread/")
    assert send(page)["title"] == "Shortbread"


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_basic_file_form_posts_privately_when_javascript_is_unavailable(page, cookbook):
    page.get_by_label("Recipe name").fill("Family cornbread")
    page.get_by_label("Notes for the reviewer").fill("Handwritten note")
    page.locator("[data-file-input]").set_input_files(
        attachment("card.pdf", pdf_bytes(), "application/pdf")
    )
    with page.expect_navigation() as nav:
        page.get_by_role("button", name="Send for review").click()
    assert nav.value.request.method == "POST", (
        "the fallback exposed form fields in the URL"
    )
    assert page.url.endswith("/api/submissions")
    assert nav.value.status == 201
    (manifest,) = cookbook.glob("*/manifest.json")
    stored = json.loads(manifest.read_text())
    assert (
        stored["title"] == "Family cornbread" and stored["notes"] == "Handwritten note"
    )
    assert [f["original_name"] for f in stored["files"]] == ["card.pdf"]


def test_reviewer_can_reach_the_anonymous_review_page(page, cookbook):
    page.get_by_label("Recipe name").fill("Sourdough starter")
    page.locator("[data-file-input]").set_input_files(
        attachment("card.jpg", image_bytes(), "image/jpeg")
    )
    receipt = send(page)
    stored = json.loads((cookbook / receipt["id"] / "manifest.json").read_text())
    assert stored["title"] == "Sourdough starter"
    api = page.url.rsplit("/submit/", 1)[0]
    with page.context.expect_page() as tab:
        page.evaluate("url => window.open(url)", api + "/admin/uploads/")
    reviewer = tab.value
    reviewer.wait_for_load_state()
    # Without Cloudflare Access there is no queue, only the sign-in message.
    expect(reviewer.locator("[data-auth-panel]")).to_be_visible()
    expect(reviewer.locator("[data-review-queue]")).to_be_hidden()
    expect(reviewer.locator("[data-auth-status]")).to_contain_text("Cloudflare Access")
    assert reviewer.get_by_text("Sourdough starter").count() == 0
    review_status = page.evaluate(
        "() => document.querySelector('[data-upload-status]').dataset.kind"
    )
    assert review_status == "success"


def test_invalid_link_does_not_send_the_attached_files(page, cookbook):
    posts = []
    page.on(
        "request",
        lambda request: posts.append(request.url) if request.method == "POST" else None,
    )
    page.locator("[data-file-input]").set_input_files(
        attachment("card.jpg", image_bytes(), "image/jpeg")
    )
    page.get_by_label("Recipe name").fill("Pickles")
    source = page.get_by_label("Recipe link")
    source.fill("ftp://example.org/pickles")
    page.get_by_role("button", name="Send for review").click()
    assert not source.evaluate("el => el.checkValidity()"), (
        "the web-only URL rule was left to the server"
    )
    expect(source).to_be_focused()
    assert not posts
    source.fill("")
    assert [f["original_name"] for f in send(page)["files"]] == ["card.jpg"]


def test_pasting_just_a_recipe_link_sends_no_empty_attachment(page, cookbook):
    link = "https://example.com/recipes/apple-pie/"
    page.get_by_label("Recipe name").fill("Apple pie")
    page.get_by_label("Recipe link").fill(link)
    receipt = send(page)
    stored = json.loads((cookbook / receipt["id"] / "manifest.json").read_text())
    assert stored["source_url"] == link
    assert stored["files"] == []
    expect(page.locator("[data-upload-status]")).to_contain_text("link was sent")
