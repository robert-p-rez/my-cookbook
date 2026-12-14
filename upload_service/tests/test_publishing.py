"""Publishing a reviewed draft to the repository, against a stub GitHub API."""

from __future__ import annotations

import pytest

from upload_service.publishing import (
    PublishError,
    draft_title,
    slugify,
    update_category_index,
    update_root_count,
)
from upload_service.tests.github_stub import INITIAL, serve_stub


BAKING_INDEX = """---
title: Baking & Sweets
---

# Baking & Sweets

<div class="cb-link-list">
  <a href="apple_muffins/">Apple Muffins</a>
  <a href="waffles/">Classic Waffles</a>
</div>
"""

ROOT_INDEX = """---
title: Browse Recipes
---

# Browse Recipes

<div class="cb-link-list">
  <a href="baking/">Baking &amp; Sweets · 2 recipes</a>
  <a href="mains/">Weeknight Mains · 5 recipes</a>
  <a href="apps/">Apps &amp; Sides · 1 recipes</a>
  <a href="../tags/">Browse by Tag</a>
</div>
"""

RECIPE = """---
title: "Oat Milk Chocolate Pudding"
tags: ["dessert", "chocolate"]
---

# Oat Milk Chocolate Pudding

## Ingredients

- 1 cup milk
- 2 tablespoons cocoa

## Instructions

1. Stir everything together.
2. Cook until thick.
"""

BASE_FILES = {
    "docs/recipes/baking/index.md": BAKING_INDEX,
    "docs/recipes/mains/index.md": "---\ntitle: Weeknight Mains\n---\n\n# Weeknight Mains\n\n<div class=\"cb-link-list\">\n  <a href=\"chili/\">Easy Homemade Chili</a>\n</div>\n",
    "docs/recipes/apps/index.md": "---\ntitle: Apps & Sides\n---\n\n# Apps & Sides\n\n<div class=\"cb-link-list\">\n  <a href=\"rad_salad/\">Rad Salad</a>\n</div>\n",
    "docs/recipes/index.md": ROOT_INDEX,
    "docs/recipes/baking/waffles.md": "# Classic Waffles\n",
    "docs/recipes/baking/apple_muffins.md": "# Apple Muffins\n",
}


@pytest.fixture
def stub_github():
    with serve_stub(BASE_FILES) as pair:
        yield pair


def test_slugify_lowercases_and_joins_words() -> None:
    assert slugify("Oat Milk Chocolate Pudding") == "oat_milk_chocolate_pudding"
    assert slugify("Nana's Lemon Bars!") == "nana_s_lemon_bars"
    assert slugify("Crème Brûlée") == "creme_brulee"
    assert slugify("   ") == ""


def test_draft_title_reads_frontmatter_then_heading() -> None:
    assert draft_title(RECIPE) == "Oat Milk Chocolate Pudding"
    assert draft_title("# Simple Soup\n") == "Simple Soup"
    assert draft_title("no title here\n") == ""


def test_category_index_entry_is_placed_alphabetically() -> None:
    updated = update_category_index(BAKING_INDEX, "oat_milk_chocolate_pudding", "Oat Milk Chocolate Pudding")

    links = [line.strip() for line in updated.splitlines() if "<a href=" in line]
    assert links == [
        '<a href="apple_muffins/">Apple Muffins</a>',
        '<a href="waffles/">Classic Waffles</a>',
        '<a href="oat_milk_chocolate_pudding/">Oat Milk Chocolate Pudding</a>',
    ]


def test_publishing_same_recipe_twice_does_not_duplicate_its_link() -> None:
    once = update_category_index(BAKING_INDEX, "oat_milk_chocolate_pudding", "Oat Milk Chocolate Pudding")
    twice = update_category_index(once, "oat_milk_chocolate_pudding", "Oat Milk Chocolate Pudding")

    assert twice == once


def test_root_count_is_replaced_for_only_the_chosen_category() -> None:
    updated = update_root_count(ROOT_INDEX, "baking", 3)

    assert "Baking &amp; Sweets · 3 recipes" in updated
    assert "Weeknight Mains · 5 recipes" in updated
    assert "Apps &amp; Sides · 1 recipes" in updated
    with pytest.raises(PublishError):
        update_root_count(ROOT_INDEX, "dessert", 1)


def test_publisher_commits_recipe_links_and_count_together(stub_github) -> None:
    from upload_service.publishing import GitHubPublisher

    state, api = stub_github
    result = GitHubPublisher(token="test-token", api_base=api).publish(RECIPE, category="baking")

    assert result["path"] == "docs/recipes/baking/oat_milk_chocolate_pudding.md"
    assert result["url"] == "/recipes/baking/oat_milk_chocolate_pudding/"
    assert len(result["commit"]) == 40

    assert state.ref == result["commit"]
    files = state.files
    assert files["docs/recipes/baking/oat_milk_chocolate_pudding.md"] == RECIPE
    assert '<a href="oat_milk_chocolate_pudding/">Oat Milk Chocolate Pudding</a>' in files["docs/recipes/baking/index.md"]
    assert "Baking &amp; Sweets · 3 recipes" in files["docs/recipes/index.md"]
    assert state.commits[result["commit"]]["parents"] == [INITIAL]
    assert "Oat Milk Chocolate Pudding" in state.commits[result["commit"]]["message"]


def test_publisher_uses_a_suffix_when_the_slug_exists(stub_github) -> None:
    from upload_service.publishing import GitHubPublisher

    state, api = stub_github
    state.seed("docs/recipes/baking/oat_milk_chocolate_pudding.md", "# Someone else's pudding\n")
    result = GitHubPublisher(token="t", api_base=api).publish(RECIPE, category="baking")

    assert result["path"] == "docs/recipes/baking/oat_milk_chocolate_pudding_2.md"
    assert state.files["docs/recipes/baking/oat_milk_chocolate_pudding.md"] == "# Someone else's pudding\n"
    assert '<a href="oat_milk_chocolate_pudding_2/">' in state.files["docs/recipes/baking/index.md"]


def test_publisher_retries_once_when_the_branch_moves(stub_github) -> None:
    from upload_service.publishing import GitHubPublisher

    state, api = stub_github
    state.reject_patch_once = True
    result = GitHubPublisher(token="t", api_base=api).publish(RECIPE, category="baking")

    assert state.ref == result["commit"]
    patches = [path for method, path in state.requests if method == "PATCH"]
    assert len(patches) == 2


def test_publisher_refuses_when_github_refuses_the_token(stub_github) -> None:
    from upload_service.publishing import GitHubPublisher

    state, api = stub_github
    state.refuse = True

    with pytest.raises(PublishError) as error:
        GitHubPublisher(token="t", api_base=api).publish(RECIPE, category="baking")

    assert error.value.status_code == 502
    assert "GitHub" in str(error.value)
