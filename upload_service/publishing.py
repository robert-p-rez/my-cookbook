"""Publish a reviewed draft into the cookbook repository as one GitHub commit.

The admin review page sits on the upload service, which has no git checkout.
Publishing therefore goes through GitHub's git data API: three blobs (the new
recipe page, the category index with its link, and the recipes index with its
count), one tree, one commit, and a fast-forward-only ref update on the release
branch. CI then builds that commit and the deploy worker releases it — the same
path a hand-pushed commit takes.
"""

from __future__ import annotations

import base64
import html
import json
import re
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


CATEGORIES = {
    "baking": "Baking & Sweets",
    "mains": "Weeknight Mains",
    "apps": "Apps & Sides",
}
DEFAULT_REPO = "robert-p-rez/my-cookbook"
DEFAULT_BRANCH = "hermes"
DEFAULT_API = "https://api.github.com"

LINK_LIST = re.compile(r'(<div class="cb-link-list">\n)(.*?)(</div>)', re.DOTALL)
ANCHOR_LINE = re.compile(r'^\s*<a href="[^"]+">(.*?)</a>\s*$')


class PublishError(Exception):
    """A publish that should be reported to the reviewer, with its HTTP status."""

    def __init__(self, detail: str, status_code: int = 502) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def slugify(title: str) -> str:
    """A page name that reads like the existing recipe files."""
    decomposed = unicodedata.normalize("NFKD", title)
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    slug = re.sub(r"[^a-z0-9]+", "_", plain.lower()).strip("_")
    return slug[:64].rstrip("_")


def draft_title(text: str) -> str:
    """The recipe name the parser wrote into the draft, frontmatter first."""
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                break
            match = re.match(r"title:\s*(.+)$", line)
            if match:
                raw = match.group(1).strip()
                if raw.startswith('"'):
                    try:
                        parsed = json.loads(raw)
                    except ValueError:
                        parsed = raw.strip('"')
                elif raw.startswith("'") and raw.endswith("'") and len(raw) > 1:
                    parsed = raw[1:-1].replace("''", "'")
                else:
                    parsed = raw
                if isinstance(parsed, str) and parsed.strip():
                    return parsed.strip()
    for line in lines:
        if line.startswith("# "):
            name = line[2:].strip()
            if name:
                return name
    return ""


def _link_list(index_text: str, where: str) -> re.Match[str]:
    match = LINK_LIST.search(index_text)
    if match is None:
        raise PublishError(f"The {where} has no recipe link list to update.", 502)
    return match


def count_category_links(index_text: str) -> int:
    match = _link_list(index_text, "category index")
    return sum(1 for line in match.group(2).splitlines() if ANCHOR_LINE.match(line))


def update_category_index(index_text: str, slug: str, title: str) -> str:
    """Add the recipe's link in title order, unless it is already listed."""
    match = _link_list(index_text, "category index")
    inner = match.group(2)
    if f'<a href="{slug}/"' in inner:
        return index_text

    entries: list[tuple[str, str]] = []
    others: list[str] = []
    for line in inner.splitlines():
        anchor = ANCHOR_LINE.match(line)
        if anchor:
            entries.append((html.unescape(anchor.group(1)).casefold(), line))
        elif line.strip():
            others.append(line)
    link = f'  <a href="{slug}/">{html.escape(title, quote=False)}</a>'
    entries.append((html.unescape(title).casefold(), link))
    if others:
        raise PublishError("The category index contains lines this publisher does not edit.", 502)
    entries.sort(key=lambda item: item[0])
    trailing = "\n" if inner.endswith("\n") else ""
    updated_inner = "\n".join(line for _, line in entries) + trailing
    return index_text[:match.start(2)] + updated_inner + index_text[match.end(2):]


def update_root_count(root_text: str, category: str, count: int) -> str:
    """Keep the category's recipe count on the Browse Recipes page in step."""
    label = CATEGORIES.get(category)
    if label is None:
        raise PublishError(f"Unknown recipe category: {category}", 422)
    escaped = re.escape(html.escape(label, quote=False))
    pattern = re.compile(
        r'(<a href="' + re.escape(category) + r'/">' + escaped + r" · )\d+( recipes</a>)"
    )
    if pattern.search(root_text) is None:
        raise PublishError(
            f"Could not find the {label} count in docs/recipes/index.md.", 502
        )
    return pattern.sub(
        lambda hit: f"{hit.group(1)}{count}{hit.group(2)}", root_text, count=1
    )


class GitHubPublisher:
    """One commit on the release branch, built with GitHub's git data API."""

    def __init__(
        self,
        token: str,
        repo: str = DEFAULT_REPO,
        branch: str = DEFAULT_BRANCH,
        api_base: str = DEFAULT_API,
    ) -> None:
        self._token = token
        self._repo = repo
        self._branch = branch
        self._api_base = api_base.rstrip("/")

    def _request(
        self, method: str, path: str, payload: dict | None = None
    ) -> tuple[int, dict]:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = Request(
            self._api_base + path,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "cookbook-upload",
                "Content-Type": "application/json",
            },
        )
        try:
            with urlopen(request, timeout=25) as response:
                return response.status, json.loads(response.read() or b"{}")
        except HTTPError as error:
            try:
                body = json.loads(error.read() or b"{}")
            except ValueError:
                body = {}
            return error.code, body if isinstance(body, dict) else {}
        except (URLError, TimeoutError, OSError) as error:
            raise PublishError(
                f"The GitHub API could not be reached ({type(error).__name__}).", 502
            ) from None

    @staticmethod
    def _error(status: int, body: dict) -> PublishError:
        if status in (401, 403):
            return PublishError(
                "GitHub refused the publishing token (or it lacks permission to write to this repository).",
                502,
            )
        message = body.get("message") if isinstance(body, dict) else ""
        reason = message if isinstance(message, str) and message else f"HTTP {status}"
        return PublishError(f"GitHub could not publish the recipe: {reason}", 502)

    def _fetch_text(self, path: str, ref: str) -> str | None:
        status, body = self._request(
            "GET", f"/repos/{self._repo}/contents/{quote(path, safe='/')}?ref={ref}"
        )
        if status == 404:
            return None
        if status != 200:
            raise self._error(status, body)
        try:
            content = base64.b64decode(body.get("content", "")).decode("utf-8")
        except (ValueError, TypeError):
            raise PublishError("GitHub returned a file that was not readable.", 502) from None
        return content

    def publish(
        self, recipe_markdown: str, category: str, fallback_title: str = ""
    ) -> dict[str, str]:
        """Commit the draft and its index updates; return commit, path and URL."""
        if category not in CATEGORIES:
            raise PublishError(f"Unknown recipe category: {category}", 422)
        content = recipe_markdown if recipe_markdown.endswith("\n") else recipe_markdown + "\n"
        title = draft_title(content) or fallback_title.strip()
        slug_base = slugify(title)
        if not slug_base:
            raise PublishError("The draft has no usable title to name the recipe page.", 422)

        category_path = f"docs/recipes/{category}/index.md"
        root_path = "docs/recipes/index.md"

        for attempt in range(2):
            status, ref_body = self._request(
                "GET", f"/repos/{self._repo}/git/ref/heads/{self._branch}"
            )
            if status != 200:
                raise self._error(status, ref_body)
            head = ref_body["object"]["sha"]

            category_index = self._fetch_text(category_path, head)
            root_index = self._fetch_text(root_path, head)
            if category_index is None or root_index is None:
                raise self._error(404, {"message": "the recipe index pages are missing"})

            slug = slug_base
            suffix = 2
            while self._fetch_text(f"docs/recipes/{category}/{slug}.md", head) is not None:
                slug = f"{slug_base}_{suffix}"
                suffix += 1
                if suffix > 50:
                    raise PublishError("Too many existing recipes share this name.", 500)

            recipe_path = f"docs/recipes/{category}/{slug}.md"
            updated_category = update_category_index(category_index, slug, title)
            updated_root = update_root_count(
                root_index, category, count_category_links(updated_category)
            )

            blobs: dict[str, str] = {}
            for path, text in (
                (recipe_path, content),
                (category_path, updated_category),
                (root_path, updated_root),
            ):
                status, blob = self._request(
                    "POST",
                    f"/repos/{self._repo}/git/blobs",
                    {"content": text, "encoding": "utf-8"},
                )
                if status != 201:
                    raise self._error(status, blob)
                blobs[path] = blob["sha"]

            status, commit_info = self._request(
                "GET", f"/repos/{self._repo}/git/commits/{head}"
            )
            if status != 200:
                raise self._error(status, commit_info)
            status, tree = self._request(
                "POST",
                f"/repos/{self._repo}/git/trees",
                {
                    "base_tree": commit_info["tree"]["sha"],
                    "tree": [
                        {"path": path, "mode": "100644", "type": "blob", "sha": sha}
                        for path, sha in blobs.items()
                    ],
                },
            )
            if status != 201:
                raise self._error(status, tree)
            status, commit = self._request(
                "POST",
                f"/repos/{self._repo}/git/commits",
                {
                    "message": f'Add "{title}" from the review queue',
                    "tree": tree["sha"],
                    "parents": [head],
                },
            )
            if status != 201:
                raise self._error(status, commit)
            status, patched = self._request(
                "PATCH",
                f"/repos/{self._repo}/git/refs/heads/{self._branch}",
                {"sha": commit["sha"], "force": False},
            )
            if status == 200:
                return {
                    "commit": commit["sha"],
                    "path": recipe_path,
                    "url": f"/recipes/{category}/{slug}/",
                }
            if status in (409, 422) and attempt == 0:
                continue
            raise self._error(status, patched)
        raise PublishError("The cookbook repository changed while publishing. Try again.", 409)
