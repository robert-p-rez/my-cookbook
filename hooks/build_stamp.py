"""Build-time stamp for the footer.

Runs inside ``mkdocs build`` (and ``mkdocs serve``), so the values describe
the build rather than the author's checkout:

* ``copyright`` — the four-digit year is refreshed to the current year, so
  the footer can never go stale.
* ``extra.git_commit`` — the revision the site was built from, taken from the
  ``GIT_COMMIT`` environment variable (supplied as a Docker build arg).
  Absent when the variable is unset, and the footer then omits the line.

The same revision is appended to the CSS and JavaScript asset URLs, so a new
release invalidates the browser and edge copies immediately. Cloudflare caches
``.js``/``.css`` by extension for four hours and does not know the origin
changed; without the query string an admin would keep the old review-page script
after a deploy.
"""

from __future__ import annotations

import datetime
import os
import re
from typing import Any

YEAR_PATTERN = re.compile(r"\b20\d{2}\b")
ASSET_PATTERN = re.compile(
    r"(?:\.\./)*(?:styles/recipes\.css|javascripts/(?:uploads|kitchen)\.js)(?![?\w.])"
)


def on_config(config: Any) -> Any:
    year = str(datetime.date.today().year)
    if config.copyright:
        config.copyright = YEAR_PATTERN.sub(year, config.copyright, count=1)

    commit = os.environ.get("GIT_COMMIT", "").strip()
    if commit:
        config.extra["git_commit"] = commit[:12]

    return config


def on_post_page(output: str, *, page: Any, config: Any) -> str:
    commit = config.extra.get("git_commit", "")
    if not commit:
        return output
    return ASSET_PATTERN.sub(lambda match: f"{match.group(0)}?v={commit}", output)
