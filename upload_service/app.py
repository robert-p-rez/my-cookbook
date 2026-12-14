"""Recipe submission service for the cookbook.

Two surfaces, deliberately separated:

*Public* — anyone with the link can read the submit page and send recipe
material: photos of a card, a PDF (a print-to-PDF of a recipe page works), or
just a link. Submitting must never require an account of its own, so nothing
here consults an identity header:

    GET  /api/health
    POST /api/submissions

Two guards apply to the write. It is protected against cross-site posts by the
``Origin`` check, and against trivial abuse by a per-client rate limit. An
optional ``SUBMITTER_ALLOWLIST`` narrows it further to invited people: when set,
the caller must arrive through Cloudflare Access as one of those addresses, and
a request with no identity is refused rather than assumed to be fine.

*Admin* — reviewing, reading, and deleting submissions stays private. These
routes live under ``/admin/`` rather than ``/api/`` so the Cloudflare Access
rule that already protects the review page covers them too, with no separate
path to remember:

    GET    /admin/api/session
    GET    /admin/api/submissions
    GET    /admin/api/submissions/{id}/preview
    POST   /admin/api/submissions/{id}/publish
    GET    /admin/api/submissions/{id}/files/{filename}
    DELETE /admin/api/submissions/{id}/files/{filename}
    DELETE /admin/api/submissions/{id}
    GET    /admin/api/submitters
    POST   /admin/api/submitters/{guid}/deny
    POST   /admin/api/submitters/{guid}/allow

Publishing a draft commits it to the site repository through GitHub's API. It
is restricted to the single owner address (``PUBLISH_ADMIN_EMAIL``) and needs a
``GITHUB_TOKEN`` on this service; without the token the review page still shows
the draft and the preview, but has no publish control.

Everyone who submits is recorded as a submitter with a GUID, and can be denied
after the fact — denying also deletes everything they sent. That is the model:
validate at the edge with Cloudflare Access, attribute on the way in, revoke
later if it turns out to be needed.

They **fail closed**: they require the Cloudflare Access identity header and
reject anything without it. There is deliberately no fallback identity, so a
request that reaches the service without passing through Access is refused
rather than trusted.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import threading
import time
import uuid
import warnings
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlparse

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse, HTMLResponse
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel
from pypdf import PdfReader
from starlette.concurrency import run_in_threadpool

from .converter import UNTITLED, derived_title
from .jobs import Worker, generation
from .preview import render_preview
from .publishing import CATEGORIES, DEFAULT_API, DEFAULT_BRANCH, DEFAULT_REPO, GitHubPublisher, PublishError


MAX_FILES = 20
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_DOCUMENT_BYTES = 25 * 1024 * 1024
MAX_DOCUMENT_PAGES = 100
MAX_TOTAL_BYTES = 90 * 1024 * 1024
MAX_SOURCE_URL_LENGTH = 500
SUBMITTER_COOKIE = "cookbook_submitter"
COOKIE_MAX_AGE_SECONDS = 60 * 60 * 24 * 365
REGISTRY_FILENAME = "submitters.json"
SUBMISSION_ID_PATTERN = re.compile(r"^[a-f0-9]{32}$")
ALLOWED_IMAGE_FORMATS = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "WEBP": ("webp", "image/webp"),
}
PDF_MAGIC = b"%PDF-"
DOCUMENT_MEDIA_TYPE = "application/pdf"

Image.MAX_IMAGE_PIXELS = 50_000_000
warnings.simplefilter("error", Image.DecompressionBombWarning)


@dataclass(frozen=True)
class Settings:
    upload_root: Path
    allowed_origins: tuple[str, ...]
    submissions_per_window: int = 5
    rate_limit_window_seconds: int = 600
    submitter_allowlist: tuple[str, ...] = ()
    require_identity: bool = False
    lan_submitter_email: str = "home@local"
    openrouter_api_key: str = field(default="", repr=False)
    openrouter_model: str = "google/gemini-3.5-flash"
    publish_admin: str = "robertjasonperez@gmail.com"
    github_token: str = field(default="", repr=False)
    github_repo: str = DEFAULT_REPO
    github_branch: str = DEFAULT_BRANCH
    github_api_base: str = DEFAULT_API

    @classmethod
    def from_environment(cls) -> "Settings":
        raw_origins = os.environ.get(
            "ALLOWED_ORIGIN", "https://cook.perezdev.com,https://cookbook.home.arpa"
        )
        origins = tuple(
            origin.strip().rstrip("/")
            for origin in raw_origins.split(",")
            if origin.strip()
        )
        raw_allowlist = os.environ.get("SUBMITTER_ALLOWLIST", "")
        allowlist = tuple(
            email.strip().lower() for email in raw_allowlist.split(",") if email.strip()
        )
        return cls(
            upload_root=Path(os.environ.get("UPLOAD_ROOT", "/data/uploads")).resolve(),
            allowed_origins=origins,
            openrouter_api_key=os.environ.get("OPENROUTER_API_KEY", "").strip(),
            openrouter_model=os.environ.get("OPENROUTER_MODEL") or cls.openrouter_model,
            publish_admin=os.environ.get("PUBLISH_ADMIN_EMAIL", "robertjasonperez@gmail.com").strip().lower(),
            github_token=os.environ.get("GITHUB_TOKEN", "").strip(),
            submissions_per_window=int(os.environ.get("SUBMISSIONS_PER_WINDOW", "5")),
            rate_limit_window_seconds=int(
                os.environ.get("RATE_LIMIT_WINDOW_SECONDS", "600")
            ),
            submitter_allowlist=allowlist,
            require_identity=os.environ.get("SUBMIT_REQUIRES_IDENTITY", "").strip().lower()
            in {"1", "true", "yes", "on"},
            lan_submitter_email=os.environ.get(
                "LAN_SUBMITTER_EMAIL", "home@local"
            ).strip().lower(),
        )


@dataclass(frozen=True)
class AccessIdentity:
    email: str
    subject: str


class PublishRequest(BaseModel):
    category: str


@dataclass
class RateLimiter:
    """Sliding-window counter, held in memory.

    A public write endpoint that stores files needs a ceiling; this is the
    cheapest one that needs no extra infrastructure. ``limit <= 0`` disables it.
    """

    limit: int
    window_seconds: int
    _events: dict[str, list[float]] = field(default_factory=dict)

    def acquire(self, key: str, now: float | None = None) -> int:
        """Reserve one submission; return zero on success or seconds to wait."""
        if self.limit <= 0:
            return 0
        moment = time.monotonic() if now is None else now
        cutoff = moment - self.window_seconds

        events = [stamp for stamp in self._events.get(key, []) if stamp > cutoff]
        if len(events) >= self.limit:
            self._events[key] = events
            return math.ceil(events[0] + self.window_seconds - moment)

        events.append(moment)
        self._events[key] = events
        self._prune(cutoff)
        return 0

    def _prune(self, cutoff: float) -> None:
        self._events = {
            key: stamps
            for key, stamps in self._events.items()
            if stamps and stamps[-1] > cutoff
        }


class SubmitterRegistry:
    """Who has proved an address, and who has since been turned away.

    A single JSON file rewritten under a lock: the population is one family, so
    this beats standing up a database. Keyed by lower-cased email, because that
    is the identifier Cloudflare Access vouches for.

    Each record carries a GUID minted on first sight. The GUID is handed back to
    the browser as a cookie, so a returning visitor stays attributed — and
    therefore revocable — without proving their address again.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {"submitters": {}}
        data.setdefault("submitters", {})
        return data

    def _save(self, data: dict[str, Any]) -> None:
        temporary = self._path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        temporary.replace(self._path)

    def get(self, email: str) -> dict[str, Any] | None:
        return self._load()["submitters"].get(email.strip().lower())

    def by_guid(self, guid: str) -> dict[str, Any] | None:
        if not guid:
            return None
        for record in self._load()["submitters"].values():
            if record.get("guid") == guid:
                return record
        return None

    def all(self) -> list[dict[str, Any]]:
        records = list(self._load()["submitters"].values())
        records.sort(key=lambda item: item.get("last_seen", ""), reverse=True)
        return records

    def touch(self, email: str) -> dict[str, Any]:
        """The record for this address, minted on first sight."""
        key = email.strip().lower()
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            data = self._load()
            record = data["submitters"].get(key)
            if record is None:
                record = {
                    "guid": uuid.uuid4().hex,
                    "email": key,
                    "first_seen": now,
                    "last_seen": now,
                    "status": "active",
                    "denied_at": None,
                    "submissions": [],
                }
                data["submitters"][key] = record
            else:
                record["last_seen"] = now
            self._save(data)
            return dict(record)

    def attach(self, email: str, submission_id: str) -> None:
        key = email.strip().lower()
        with self._lock:
            data = self._load()
            record = data["submitters"].get(key)
            if record is None:
                return
            if submission_id not in record["submissions"]:
                record["submissions"].append(submission_id)
            self._save(data)

    def detach(self, submission_id: str) -> None:
        with self._lock:
            data = self._load()
            for record in data["submitters"].values():
                if submission_id in record.get("submissions", []):
                    record["submissions"].remove(submission_id)
            self._save(data)

    def set_status(
        self, guid: str, status: str, cleared: list[str] | None = None
    ) -> dict[str, Any] | None:
        with self._lock:
            data = self._load()
            for record in data["submitters"].values():
                if record.get("guid") != guid:
                    continue
                record["status"] = status
                record["denied_at"] = (
                    datetime.now(timezone.utc).isoformat()
                    if status == "denied"
                    else None
                )
                if cleared:
                    record["submissions"] = [
                        item
                        for item in record.get("submissions", [])
                        if item not in cleared
                    ]
                self._save(data)
                return dict(record)
        return None


def inline_disposition(name: str) -> str:
    """A Content-Disposition that cannot break out of the header.

    Uploaded names are attacker-controlled, so anything that is not plain
    filename punctuation is replaced rather than escaped.
    """
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", name).strip() or "recipe.pdf"
    return f'inline; filename="{cleaned}"'


def validate_source_url(raw: str) -> str:
    """Accept only a full http(s) link, or nothing at all."""
    value = raw.strip()
    if not value:
        return ""
    if len(value) > MAX_SOURCE_URL_LENGTH:
        raise HTTPException(
            status_code=422,
            detail=f"Recipe link must be {MAX_SOURCE_URL_LENGTH} characters or fewer",
        )
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(
            status_code=422, detail="Recipe link must be a full http:// or https:// URL"
        )
    return value


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_environment()
    settings.upload_root.mkdir(parents=True, exist_ok=True)
    limiter = RateLimiter(
        limit=settings.submissions_per_window,
        window_seconds=settings.rate_limit_window_seconds,
    )
    registry = SubmitterRegistry(settings.upload_root / REGISTRY_FILENAME)
    worker = Worker(settings.upload_root, settings.openrouter_api_key, settings.openrouter_model)

    @asynccontextmanager
    async def lifespan(_app):
        if worker.key:
            worker.thread.start()
        try:
            yield
        finally:
            worker.stop.set()
            worker.wake.set()
            if worker.thread.is_alive():
                worker.thread.join(timeout=1)

    app = FastAPI(
        title="Cookbook upload service",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def secure_api_responses(request: Request, call_next: Any) -> Response:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def verify_origin(request: Request) -> None:
        """Block cross-site writes.

        The submit endpoint is public, so this is what stops another site from
        posting into the queue through a visitor's browser. A non-browser client
        can forge the header, which is why the rate limit sits alongside it.
        """
        origin = request.headers.get("origin", "").rstrip("/")
        if origin not in settings.allowed_origins:
            raise HTTPException(status_code=403, detail="Request origin is not allowed")

    def request_identity(request: Request) -> str:
        """The Cloudflare Access email, or "" if the request did not come
        through Access."""
        return request.headers.get("cf-access-authenticated-user-email", "").strip()

    def require_admin_identity(request: Request) -> AccessIdentity:
        """Identity for the private surface. Fails closed.

        Cloudflare Access injects this header for signed-in users. Its absence
        means the request did not come through Access, so it is refused rather
        than defaulted to something trusted.
        """
        email = request_identity(request)
        if not email:
            # 401, not 403: the caller is unauthenticated rather than forbidden,
            # and the review page needs to tell those apart to avoid reporting a
            # rejected origin as a missing sign-in.
            raise HTTPException(status_code=401, detail="Administrator access is required")
        return AccessIdentity(
            email=email,
            subject=request.headers.get("cf-access-user-id", "").strip(),
        )

    def resolve_caller(request: Request) -> dict[str, str]:
        """Who is sending this, and how we know.

        Three ways in, most authoritative first: the Cloudflare Access header
        (a live sign-in), the GUID cookie (this browser seen before), and the
        ``k`` link parameter (a bookmarked personal link, which involves no
        Cloudflare round-trip at all).

        Whichever route it took, the answer is a submitter record — so anything
        sent is attributed, and can be denied afterwards.
        """
        email = request_identity(request)
        if email:
            return {"email": email.lower(), "via": "cloudflare", "guid": ""}
        guid = request.cookies.get(SUBMITTER_COOKIE, "").strip()
        via = "cookie"
        if not guid:
            guid = request.query_params.get("k", "").strip().lower()
            via = "link"
        record = registry.by_guid(guid) if guid else None
        if record:
            return {"email": record["email"], "via": via, "guid": record["guid"]}

        # Nothing personal, but the request came in over the loopback listener,
        # which means it arrived through the LAN portal on the house network —
        # not through the tunnel. Being indoors is the credential; asking for
        # one here would defeat the point of the portal. nginx sets this header
        # from the listening port, so it cannot be forged from outside.
        if request.headers.get("x-ingress", "").strip().lower() == "lan":
            return {"email": settings.lan_submitter_email, "via": "lan", "guid": ""}

        return {"email": "", "via": "none", "guid": ""}

    def refusal_for(caller: dict[str, str]) -> str:
        """Why this caller may not submit, or "" when they may.

        Denial always wins, so blocking someone works whichever way they
        come back. ``SUBMITTER_ALLOWLIST`` is the invite-only mode;
        ``SUBMIT_REQUIRES_IDENTITY`` is the open-but-validated mode.
        """
        email = caller["email"]
        if email:
            record = registry.get(email)
            if record and record.get("status") == "denied":
                return "This address is no longer permitted to submit"
        if settings.submitter_allowlist and email not in settings.submitter_allowlist:
            return "Submissions are limited to invited people"
        if settings.require_identity and not email:
            return "Please open this page through cook.perezdev.com to confirm your email"
        return ""

    def client_key(request: Request) -> str:
        """Best available client address.

        Requests arrive through cloudflared and then nginx, so the socket peer
        is a container rather than the submitter. Cloudflare's own header is the
        only one that carries the real client.
        """
        for header in ("cf-connecting-ip", "x-real-ip"):
            value = request.headers.get(header, "").strip()
            if value:
                return value
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    def submission_directory(submission_id: str) -> Path:
        if not SUBMISSION_ID_PATTERN.fullmatch(submission_id):
            raise HTTPException(status_code=404, detail="Submission not found")
        return settings.upload_root / submission_id

    def load_manifest(submission_id: str) -> dict[str, Any]:
        manifest_path = submission_directory(submission_id) / "manifest.json"
        try:
            return json.loads(manifest_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            raise HTTPException(status_code=404, detail="Submission not found") from None

    def save_manifest(manifest: dict[str, Any]) -> None:
        target = submission_directory(manifest["id"])
        temporary_path = target / ".manifest.json.tmp"
        temporary_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        temporary_path.replace(target / "manifest.json")

    def admin_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
        """Manifest for the review queue, carrying private file URLs."""
        submission_id = manifest["id"]
        copy = dict(manifest)
        status = generation(submission_directory(submission_id))
        if status:
            copy["generation"] = status
        copy["title"] = display_title(manifest, (status or {}).get("title", ""))
        copy["files"] = [
            {
                **item,
                "url": f"/admin/api/submissions/{submission_id}/files/{item['filename']}",
            }
            for item in manifest.get("files", [])
        ]
        return copy

    def display_title(manifest: dict[str, Any], draft_title: str = "") -> str:
        """What to call a submission that nobody named.

        The submitter's own name first, then the one the parser read off the
        card, then whatever the link or the file names can tell us — so an
        unnamed submission is never a blank row in the queue or the receipt.
        """
        for candidate in (manifest.get("title"), draft_title):
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        return derived_title(manifest) or UNTITLED

    def receipt(manifest: dict[str, Any]) -> dict[str, Any]:
        """What a submitter gets back: their own batch, with no private URLs."""
        return {
            "id": manifest["id"],
            "title": display_title(manifest),
            "source_url": manifest.get("source_url", ""),
            "uploaded_at": manifest["uploaded_at"],
            "files": [dict(item) for item in manifest.get("files", [])],
        }

    def probe_kind(path: Path) -> str:
        """Classify by content, never by the client's Content-Type."""
        with path.open("rb") as handle:
            head = handle.read(len(PDF_MAGIC))
        return "document" if head == PDF_MAGIC else "image"

    def describe_image(path: Path, original_name: str) -> tuple[str, str, int, int]:
        try:
            with Image.open(path) as image:
                image.verify()
                image_format = image.format
            with Image.open(path) as image:
                width, height = image.size
        except (
            UnidentifiedImageError,
            OSError,
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
        ) as exc:
            raise HTTPException(
                status_code=415,
                detail=f"{original_name} is not an image or a PDF",
            ) from exc

        if image_format not in ALLOWED_IMAGE_FORMATS:
            raise HTTPException(
                status_code=415,
                detail=f"{original_name} must be a JPEG, PNG, or WebP image, or a PDF",
            )

        extension, media_type = ALLOWED_IMAGE_FORMATS[image_format]
        return extension, media_type, width, height

    def describe_document(path: Path, original_name: str) -> int:
        try:
            pages = len(PdfReader(str(path)).pages)
        except Exception as exc:  # pypdf raises a wide range of parse errors
            raise HTTPException(
                status_code=415, detail=f"{original_name} is not a readable PDF"
            ) from exc
        if pages < 1:
            raise HTTPException(status_code=415, detail=f"{original_name} has no pages")
        if pages > MAX_DOCUMENT_PAGES:
            raise HTTPException(
                status_code=413,
                detail=f"{original_name} has {pages} pages; the limit is {MAX_DOCUMENT_PAGES}",
            )
        return pages

    async def persist_file(
        upload: UploadFile,
        target: Path,
        position: int,
        total_bytes: int,
    ) -> tuple[dict[str, Any], int]:
        """Stream one upload to disk, then describe it as an image or a PDF."""
        original_name = Path(upload.filename or "file").name[:180]
        temporary_path = target / f".{position:02d}.upload"
        size = 0

        with temporary_path.open("wb") as destination:
            while chunk := await upload.read(1024 * 1024):
                size += len(chunk)
                total_bytes += len(chunk)
                # The looser of the two per-file ceilings while the type is
                # still unknown; the tighter image ceiling is applied below.
                if size > MAX_DOCUMENT_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"{original_name} is larger than the 25 MB limit",
                    )
                if total_bytes > MAX_TOTAL_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="The upload exceeds the 90 MB batch limit",
                    )
                destination.write(chunk)

        if size == 0:
            raise HTTPException(status_code=400, detail=f"{original_name} is empty")

        if probe_kind(temporary_path) == "document":
            pages = describe_document(temporary_path, original_name)
            stored_name = f"{position:02d}-{uuid.uuid4().hex[:12]}.pdf"
            temporary_path.replace(target / stored_name)
            return (
                {
                    "kind": "document",
                    "filename": stored_name,
                    "original_name": original_name,
                    "content_type": DOCUMENT_MEDIA_TYPE,
                    "size": size,
                    "pages": pages,
                },
                total_bytes,
            )

        if size > MAX_IMAGE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"{original_name} is larger than the 15 MB image limit",
            )

        extension, media_type, width, height = describe_image(
            temporary_path, original_name
        )
        stored_name = f"{position:02d}-{uuid.uuid4().hex[:12]}.{extension}"
        temporary_path.replace(target / stored_name)

        return (
            {
                "kind": "image",
                "filename": stored_name,
                "original_name": original_name,
                "content_type": media_type,
                "size": size,
                "width": width,
                "height": height,
            },
            total_bytes,
        )

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/submitter")
    async def submitter_status(request: Request, response: Response) -> dict[str, Any]:
        """Who the caller is, and whether they may still submit.

        Read-only and about the caller alone, so it needs no Origin check. The
        page uses it to say who it thinks you are, to explain a refusal before
        you pick files, and to decide whether to nudge you about your personal
        link.
        """
        caller = resolve_caller(request)
        if caller["guid"] and caller["via"] == "link":
            # Opening a personal link plants the cookie, so the next page needs
            # no parameter at all.
            response.set_cookie(
                SUBMITTER_COOKIE,
                caller["guid"],
                max_age=COOKIE_MAX_AGE_SECONDS,
                httponly=True,
                secure=True,
                samesite="lax",
                path="/",
            )
        if not caller["email"]:
            return {
                "identified": False,
                "email": "",
                "guid": "",
                "status": "anonymous",
                "via": "none",
                "refusal": refusal_for(caller),
            }
        record = registry.get(caller["email"])
        return {
            "identified": True,
            "email": caller["email"],
            "guid": record["guid"] if record else "",
            "status": record["status"] if record else "new",
            "via": caller["via"],
            "refusal": refusal_for(caller),
        }

    @app.post("/api/submissions", status_code=201)
    async def create_submission(
        request: Request,
        response: Response,
        title: Annotated[str, Form()] = "",
        files: Annotated[list[UploadFile] | None, File()] = None,
        notes: Annotated[str, Form()] = "",
        source_url: Annotated[str, Form()] = "",
    ) -> dict[str, Any]:
        """Send recipe material for review.

        Open to anyone with the link unless ``SUBMITTER_ALLOWLIST`` or
        ``SUBMIT_REQUIRES_IDENTITY`` is configured, in which case the caller
        must have validated with Cloudflare Access first. The name is optional:
        the card usually carries its own, and the parser reads it off there.
        Either way the submission is attributed to a submitter, who can be
        denied later.
        """
        verify_origin(request)
        caller = resolve_caller(request)
        refusal = refusal_for(caller)
        if refusal:
            raise HTTPException(status_code=403, detail=refusal)
        retry_after = limiter.acquire(client_key(request))
        if retry_after:
            amount, unit = (math.ceil(retry_after / 60), "minute") if retry_after >= 60 else (retry_after, "second")
            wait = f"{amount} {unit}{'s' if amount != 1 else ''}"
            raise HTTPException(
                status_code=429,
                detail=f"Too many submissions from this connection. Try again in {wait}.",
                headers={"Retry-After": str(retry_after)},
            )

        uploads = list(files or [])
        title = title.strip()
        notes = notes.strip()
        if title and not 2 <= len(title) <= 120:
            raise HTTPException(
                status_code=422, detail="Recipe title must be 2–120 characters"
            )
        if len(notes) > 5_000:
            raise HTTPException(
                status_code=422, detail="Notes are limited to 5,000 characters"
            )
        source_url = validate_source_url(source_url)
        if len(uploads) > MAX_FILES:
            raise HTTPException(
                status_code=422, detail=f"Attach no more than {MAX_FILES} files"
            )
        if not uploads and not source_url:
            raise HTTPException(
                status_code=422,
                detail="Attach at least one photo or PDF, or paste a recipe link",
            )

        # Minted once the submission is otherwise valid, so a rejected upload
        # never creates an identity.
        submitter_record = registry.touch(caller["email"]) if caller["email"] else None

        submission_id = uuid.uuid4().hex
        target = submission_directory(submission_id)
        target.mkdir(mode=0o700)
        stored_files: list[dict[str, Any]] = []
        total_bytes = 0

        try:
            for position, upload in enumerate(uploads, start=1):
                stored_file, total_bytes = await persist_file(
                    upload, target, position, total_bytes
                )
                stored_files.append(stored_file)

            manifest = {
                "id": submission_id,
                "title": title,
                "notes": notes,
                "source_url": source_url,
                "submitted_by": caller["email"],
                "submitter_guid": submitter_record["guid"] if submitter_record else "",
                "uploaded_at": datetime.now(timezone.utc).isoformat(),
                "files": stored_files,
            }
            save_manifest(manifest)
            if submitter_record:
                registry.attach(caller["email"], submission_id)
                # The GUID comes back automatically on later visits, so someone
                # who validated once stays attributed (and revocable) without
                # being asked again.
                response.set_cookie(
                    SUBMITTER_COOKIE,
                    submitter_record["guid"],
                    max_age=COOKIE_MAX_AGE_SECONDS,
                    httponly=True,
                    secure=True,
                    samesite="lax",
                    path="/",
                )
            worker.enqueue(target)
            return receipt(manifest)
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            raise
        finally:
            for upload in uploads:
                await upload.close()

    @app.get("/admin/api/session")
    async def session_status(
        identity: AccessIdentity = Depends(require_admin_identity),
    ) -> dict[str, str | bool]:
        return {
            "authenticated": True,
            "email": identity.email,
            "can_publish": identity.email.strip().lower()
            == settings.publish_admin.strip().lower(),
            "publish_ready": bool(settings.github_token),
        }

    @app.get("/admin/api/submissions")
    async def list_submissions(
        _: AccessIdentity = Depends(require_admin_identity),
    ) -> dict[str, list[dict[str, Any]]]:
        submissions: list[dict[str, Any]] = []
        for directory in settings.upload_root.iterdir():
            if not directory.is_dir() or not SUBMISSION_ID_PATTERN.fullmatch(
                directory.name
            ):
                continue
            try:
                submissions.append(admin_manifest(load_manifest(directory.name)))
            except HTTPException:
                continue
        submissions.sort(key=lambda item: item["uploaded_at"], reverse=True)
        return {"submissions": submissions}

    @app.get("/admin/api/submissions/{submission_id}/recipe.md")
    async def download_recipe(
        submission_id: str, _: AccessIdentity = Depends(require_admin_identity),
    ) -> FileResponse:
        path = submission_directory(submission_id) / "generation" / "recipe.md"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Recipe Markdown not available")
        return FileResponse(
            path, media_type="text/markdown", filename="recipe.md",
            headers={"Content-Security-Policy": "sandbox"},
        )

    @app.get("/admin/api/submissions/{submission_id}/preview")
    async def preview_recipe(
        submission_id: str, _: AccessIdentity = Depends(require_admin_identity),
    ) -> HTMLResponse:
        """Read the Markdown draft as a plain page; never runs draft content."""
        path = submission_directory(submission_id) / "generation" / "recipe.md"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Recipe Markdown not available")
        try:
            markdown = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            raise HTTPException(
                status_code=404, detail="Recipe Markdown not available"
            ) from None
        return HTMLResponse(
            render_preview(markdown),
            headers={
                "Content-Security-Policy": (
                    "default-src 'none'; style-src 'unsafe-inline'; "
                    "img-src 'self' data:; frame-ancestors 'none'"
                ),
            },
        )

    @app.post("/admin/api/submissions/{submission_id}/publish")
    async def publish_recipe(
        submission_id: str,
        request: Request,
        body: PublishRequest,
        identity: AccessIdentity = Depends(require_admin_identity),
    ) -> dict[str, Any]:
        """Commit the draft to the site repository — owner only."""
        verify_origin(request)
        email = identity.email.strip().lower()
        if email != settings.publish_admin.strip().lower():
            raise HTTPException(
                status_code=403,
                detail="Only the cookbook owner can publish recipes",
            )
        if body.category not in CATEGORIES:
            raise HTTPException(
                status_code=422, detail="Category must be baking, mains or apps"
            )
        manifest = load_manifest(submission_id)
        if manifest.get("publication"):
            raise HTTPException(
                status_code=409, detail="This submission has already been published"
            )
        draft = submission_directory(submission_id) / "generation" / "recipe.md"
        if not draft.is_file():
            raise HTTPException(
                status_code=409, detail="There is no Markdown draft to publish yet"
            )
        if not settings.github_token:
            raise HTTPException(
                status_code=503,
                detail=(
                    "Publishing is not configured: add a GitHub token to "
                    "the upload service"
                ),
            )
        try:
            markdown = draft.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            raise HTTPException(
                status_code=409, detail="The Markdown draft is not readable"
            ) from None
        publisher = GitHubPublisher(
            token=settings.github_token,
            repo=settings.github_repo,
            branch=settings.github_branch,
            api_base=settings.github_api_base,
        )
        try:
            result = await run_in_threadpool(
                publisher.publish, markdown, body.category, display_title(manifest)
            )
        except PublishError as error:
            raise HTTPException(status_code=error.status_code, detail=error.detail) from None
        manifest["publication"] = {
            "commit": result["commit"],
            "path": result["path"],
            "url": result["url"],
            "category": body.category,
            "published_by": email,
            "published_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        save_manifest(manifest)
        return {
            **result,
            "publication": manifest["publication"],
            "submission": admin_manifest(manifest),
        }

    @app.get("/admin/api/submitters")
    async def list_submitters(
        _: AccessIdentity = Depends(require_admin_identity),
    ) -> dict[str, list[dict[str, Any]]]:
        """Everyone who has validated, with what they have sent."""
        return {"submitters": registry.all()}

    @app.post("/admin/api/submitters/{guid}/deny")
    async def deny_submitter(
        guid: str,
        request: Request,
        _: AccessIdentity = Depends(require_admin_identity),
    ) -> dict[str, Any]:
        """Turn someone away and delete everything they sent.

        Deliberately one action rather than two: the point of denying is that
        their material should not survive it.
        """
        verify_origin(request)
        record = registry.by_guid(guid)
        if record is None:
            raise HTTPException(status_code=404, detail="Submitter not found")

        removed = [
            submission_id
            for submission_id in record.get("submissions", [])
            if (settings.upload_root / submission_id / "manifest.json").is_file()
        ]
        for submission_id in removed:
            shutil.rmtree(settings.upload_root / submission_id, ignore_errors=True)

        updated = registry.set_status(guid, "denied", cleared=removed)
        return {"submitter": updated, "deleted": removed}

    @app.post("/admin/api/submitters/{guid}/allow")
    async def allow_submitter(
        guid: str,
        request: Request,
        _: AccessIdentity = Depends(require_admin_identity),
    ) -> dict[str, Any]:
        """Undo a denial. Deleted submissions are not restored."""
        verify_origin(request)
        if registry.by_guid(guid) is None:
            raise HTTPException(status_code=404, detail="Submitter not found")
        return {"submitter": registry.set_status(guid, "active")}

    @app.get("/admin/api/submissions/{submission_id}/files/{filename}")
    async def get_file(
        submission_id: str,
        filename: str,
        _: AccessIdentity = Depends(require_admin_identity),
    ) -> FileResponse:
        manifest = load_manifest(submission_id)
        item = next(
            (
                entry
                for entry in manifest.get("files", [])
                if entry["filename"] == filename
            ),
            None,
        )
        if item is None:
            raise HTTPException(status_code=404, detail="File not found")
        file_path = submission_directory(submission_id) / item["filename"]
        if not file_path.is_file():
            raise HTTPException(status_code=404, detail="File not found")

        if item["kind"] == "document":
            # Inline so the reviewer can read it without downloading; sandboxed
            # because a PDF is an active document, and combined with the
            # nosniff header set by the middleware.
            return FileResponse(
                file_path,
                media_type=DOCUMENT_MEDIA_TYPE,
                headers={
                    "Content-Disposition": inline_disposition(item["original_name"]),
                    "Content-Security-Policy": "sandbox",
                },
            )
        return FileResponse(file_path, media_type=item["content_type"])

    @app.delete("/admin/api/submissions/{submission_id}/files/{filename}")
    async def delete_file(
        submission_id: str,
        filename: str,
        request: Request,
        _: AccessIdentity = Depends(require_admin_identity),
    ) -> dict[str, Any]:
        verify_origin(request)
        manifest = load_manifest(submission_id)
        item = next(
            (
                entry
                for entry in manifest.get("files", [])
                if entry["filename"] == filename
            ),
            None,
        )
        if item is None:
            raise HTTPException(status_code=404, detail="File not found")
        # Invalidate derivatives first. A worker returning from OpenRouter never
        # recreates a generation directory that moderation has removed.
        job = submission_directory(submission_id) / "generation"
        if job.exists():
            shutil.rmtree(job)
        (submission_directory(submission_id) / item["filename"]).unlink(
            missing_ok=True
        )
        manifest["files"] = [
            entry
            for entry in manifest.get("files", [])
            if entry["filename"] != filename
        ]
        save_manifest(manifest)
        return admin_manifest(manifest)

    @app.delete("/admin/api/submissions/{submission_id}", status_code=204)
    async def delete_submission(
        submission_id: str,
        request: Request,
        _: AccessIdentity = Depends(require_admin_identity),
    ) -> Response:
        verify_origin(request)
        target = submission_directory(submission_id)
        if not (target / "manifest.json").is_file():
            raise HTTPException(status_code=404, detail="Submission not found")
        shutil.rmtree(target)
        registry.detach(submission_id)
        return Response(status_code=204)

    return app
