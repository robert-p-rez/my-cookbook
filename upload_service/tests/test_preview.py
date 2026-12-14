"""The admin draft preview renders Markdown as a safe, script-free page."""

from upload_service.preview import render_preview

RECIPE = """---
title: "Skillet Cornbread"
tags: ["baking", "cornbread", "cast iron"]
---

# Skillet Cornbread

## Ingredients

- 1 cup cornmeal
- 1 cup flour

## Instructions

1. Heat the **skillet**.
2. Bake until *golden*.
"""


def test_preview_shows_the_title_tags_ingredients_and_steps() -> None:
    document = render_preview(RECIPE)

    assert "<title>Skillet Cornbread — Draft preview</title>" in document
    assert "Draft preview" in document
    assert "baking" in document and "cast iron" in document
    assert "<h1>Skillet Cornbread</h1>" in document
    assert "<h2>Ingredients</h2>" in document
    assert "<li>1 cup cornmeal</li>" in document
    assert "<li>Bake until <em>golden</em>.</li>" in document
    assert "<strong>skillet</strong>" in document
    assert "title:" not in document


def test_preview_escapes_html_from_a_draft() -> None:
    hostile = '# Hi\n\n- <script>alert(1)</script>\n- <img src=x onerror=alert(2)>\n\n## Instructions\n\n1. <b>run</b>\n'
    document = render_preview(hostile)

    assert "<script" not in document.lower()
    assert "<img" not in document.lower()
    assert "&lt;script&gt;" in document
    assert "&lt;b&gt;run&lt;/b&gt;" in document


def test_preview_converts_markdown_links_only_to_web_addresses() -> None:
    document = render_preview("# T\n\nSee [the page](https://example.com/a) and [bad](javascript:alert(1)).\n")

    assert '<a href="https://example.com/a"' in document
    assert "javascript:" not in document
