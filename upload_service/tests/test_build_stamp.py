"""The build stamp also versions CSS/JS URLs so a release busts the CDN cache."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("build_stamp", ROOT / "hooks" / "build_stamp.py")
build_stamp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_stamp)


HTML = (
    '<link href="../styles/recipes.css">'
    '<script src="../../javascripts/uploads.js"></script>'
    '<script src="javascripts/kitchen.js"></script>'
)


def test_assets_get_the_release_revision_as_a_cache_buster() -> None:
    config = SimpleNamespace(extra={"git_commit": "abc1234"})

    output = build_stamp.on_post_page(HTML, page=None, config=config)

    assert "../styles/recipes.css?v=abc1234" in output
    assert "../../javascripts/uploads.js?v=abc1234" in output
    assert "javascripts/kitchen.js?v=abc1234" in output


def test_assets_are_untouched_without_a_revision_or_when_already_versioned() -> None:
    no_commit = SimpleNamespace(extra={})
    assert build_stamp.on_post_page(HTML, page=None, config=no_commit) == HTML

    versioned = '<script src="javascripts/uploads.js?v=old"></script>'
    config = SimpleNamespace(extra={"git_commit": "def5678"})
    assert build_stamp.on_post_page(versioned, page=None, config=config) == versioned
