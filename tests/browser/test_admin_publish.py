"""Admin preview and publish controls, driven in a real browser."""

from __future__ import annotations

import json
import socket
import threading
import time

import pytest
import uvicorn
from playwright.sync_api import expect
from starlette.staticfiles import StaticFiles

from upload_service.app import Settings, create_app
from upload_service.tests.github_stub import serve_stub


OWNER = "robertjasonperez@gmail.com"
OTHER = "gabby@example.com"
SUBMISSION_ID = "cd" * 16

RECIPE = """---
title: "Oat Milk Chocolate Pudding"
description: "Oat milk and cocoa are stirred together and chilled until set."
tags: ["dessert", "chocolate"]
---

# Oat Milk Chocolate Pudding

Oat milk and cocoa are stirred together and chilled until set.

## Ingredients

- 1 cup oat milk
- 2 tablespoons cocoa

## Instructions

1. Stir everything together.
2. Chill until set.
"""

INDEXES = {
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


def seed_draft(uploads):
    folder = uploads / SUBMISSION_ID
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(
        json.dumps(
            {
                "id": SUBMISSION_ID,
                "title": "Pudding card",
                "uploaded_at": "2026-12-14T18:00:00Z",
                "files": [],
                "source_url": "",
                "notes": "",
                "submitted_by": "",
            }
        ),
        encoding="utf-8",
    )
    generation = folder / "generation"
    generation.mkdir()
    (generation / "recipe.md").write_text(RECIPE, encoding="utf-8")
    return folder


@pytest.fixture
def admin_site(page, site, tmp_path):
    """The built site plus a stub GitHub API and publishing enabled."""
    with serve_stub(INDEXES) as (state, api):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            base = f"http://127.0.0.1:{sock.getsockname()[1]}"
            uploads = tmp_path / "uploads"
            app = create_app(
                Settings(
                    upload_root=uploads,
                    allowed_origins=(base,),
                    publish_admin=OWNER,
                    github_token="test-token",
                    github_api_base=api,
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
                page.route(
                    "**/*",
                    lambda route: (
                        route.continue_()
                        if route.request.url.startswith(base + "/")
                        else route.abort()
                    ),
                )
                yield {"base": base, "uploads": uploads, "state": state}
            finally:
                server.should_exit = True
                thread.join(timeout=5)
                assert not thread.is_alive(), "local cookbook did not shut down"


def open_admin(page, admin_site, who):
    seed_draft(admin_site["uploads"])
    page.context.set_extra_http_headers(
        {"Cf-Access-Authenticated-User-Email": who}
    )
    page.goto(admin_site["base"] + "/admin/uploads/")
    expect(page.locator("[data-private-panel]")).to_be_visible()


def test_owner_previews_and_publishes_a_draft(page, admin_site):
    open_admin(page, admin_site, OWNER)

    description = "Oat milk and cocoa are stirred together and chilled until set."
    expect(page.locator(".cb-submission-card").get_by_text(description, exact=True)).to_be_visible()

    expect(page.get_by_role("link", name="Download Markdown draft")).to_be_visible()
    preview = page.get_by_role("link", name="Preview draft")
    expect(preview).to_be_visible()
    expect(page.get_by_role("button", name="Publish to site")).to_be_enabled()

    with page.context.expect_page() as tab:
        preview.click()
    draft = tab.value
    draft.wait_for_load_state()
    expect(draft.locator("h1")).to_have_text("Oat Milk Chocolate Pudding")
    expect(draft.locator("h1 + p")).to_have_text(description)
    expect(draft.get_by_text("Draft preview — not published yet")).to_be_visible()

    page.on("dialog", lambda dialog: dialog.accept())
    page.get_by_label("Recipe category").select_option("mains")
    page.get_by_role("button", name="Publish to site").click()

    expect(page.locator("[data-queue-status]")).to_contain_text(
        "Published", timeout=8000
    )
    expect(page.locator(".cb-publication")).to_contain_text("commit")

    state = admin_site["state"]
    assert state.files["docs/recipes/mains/oat_milk_chocolate_pudding.md"] == RECIPE
    assert '<a href="oat_milk_chocolate_pudding/">Oat Milk Chocolate Pudding</a>' in state.files[
        "docs/recipes/mains/index.md"
    ]
    assert "Weeknight Mains · 2 recipes" in state.files["docs/recipes/index.md"]


def test_another_admin_gets_no_publish_controls(page, admin_site):
    open_admin(page, admin_site, OTHER)

    expect(page.get_by_role("link", name="Preview draft")).to_be_visible()
    expect(page.get_by_role("link", name="Download Markdown draft")).to_be_visible()
    assert page.get_by_role("button", name="Publish to site").count() == 0
    assert page.get_by_label("Recipe category").count() == 0
