import json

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


def send(page):
    with page.expect_response(lambda r: r.url.endswith("/api/submissions") and r.request.method == "POST") as sent:
        page.get_by_role("button", name="Send for review").click()
    response = sent.value
    assert response.status == 201, response.text()
    expect(page.locator("[data-upload-status]")).to_have_attribute("data-kind", "success")
    return response.json()


def test_correct_a_selection_without_starting_over(page, cookbook):
    page.get_by_label("Recipe name").fill("Hot cross buns")
    picker = page.locator("[data-file-input]")
    picker.set_input_files([
        attachment("wrong.jpg", image_bytes(), "image/jpeg"),
        attachment("keep.jpg", image_bytes("blue"), "image/jpeg"),
    ])
    remove = page.get_by_role("button", name="Remove wrong.jpg", exact=True)
    expect(remove).to_be_visible(timeout=1500)
    remove.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("button", name="Remove keep.jpg")).to_be_focused()
    assert [f["original_name"] for f in send(page)["files"]] == ["keep.jpg"]


def test_pasting_just_a_recipe_link_sends_no_empty_attachment(page, cookbook):
    link = "https://example.com/recipes/apple-pie/"
    page.get_by_label("Recipe name").fill("Apple pie")
    page.get_by_label("Recipe link").fill(link)
    receipt = send(page)
    stored = json.loads((cookbook / receipt["id"] / "manifest.json").read_text())
    assert stored["source_url"] == link
    assert stored["files"] == []
    expect(page.locator("[data-upload-status]")).to_contain_text("link was sent")
