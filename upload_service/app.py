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
    GET    /admin/api/submissions/{id}/files/{filename}
    DELETE /admin/api/submissions/{id}/files/{filename}
    DELETE /admin/api/submissions/{id}

They **fail closed**: they require the Cloudflare Access identity header and
reject anything without it. There is deliberately no fallback identity, so a
request that reaches the service without passing through Access is refused
rather than trusted.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
import warnings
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
from fastapi.responses import FileResponse
from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader


MAX_FILES = 20
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_DOCUMENT_BYTES = 25 * 1024 * 1024
MAX_DOCUMENT_PAGES = 100
MAX_TOTAL_BYTES = 90 * 1024 * 1024
MAX_SOURCE_URL_LENGTH = 500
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
            submissions_per_window=int(os.environ.get("SUBMISSIONS_PER_WINDOW", "5")),
            rate_limit_window_seconds=int(
                os.environ.get("RATE_LIMIT_WINDOW_SECONDS", "600")
            ),
            submitter_allowlist=allowlist,
        )


@dataclass(frozen=True)
class AccessIdentity:
    email: str
    subject: str


@dataclass
class RateLimiter:
    """Fixed-window counter, held in memory.

    A public write endpoint that stores files needs a ceiling; this is the
    cheapest one that needs no extra infrastructure. ``limit <= 0`` disables it.
    """

    limit: int
    window_seconds: int
    _events: dict[str, list[float]] = field(default_factory=dict)

    def allow(self, key: str, now: float | None = None) -> bool:
        if self.limit <= 0:
            return True
        moment = time.monotonic() if now is None else now
        cutoff = moment - self.window_seconds

        events = [stamp for stamp in self._events.get(key, []) if stamp > cutoff]
        if len(events) >= self.limit:
            self._events[key] = events
            return False

        events.append(moment)
        self._events[key] = events
        self._prune(cutoff)
        return True

    def _prune(self, cutoff: float) -> None:
        self._events = {
            key: stamps
            for key, stamps in self._events.items()
            if stamps and stamps[-1] > cutoff
        }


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

    app = FastAPI(
        title="Cookbook upload service",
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
            raise HTTPException(status_code=403, detail="Administrator access is required")
        return AccessIdentity(
            email=email,
            subject=request.headers.get("cf-access-user-id", "").strip(),
        )

    def allows_submitter(email: str) -> bool:
        """Whether this caller may submit at all.

        An empty allow-list (the default) means anyone with the link can
        submit, which is how this started. A configured list flips the write
        route to invited-people-only, and **fails closed**: a request that
        arrived without a Cloudflare Access identity is refused rather than
        assumed to be fine. That is deliberate — it is the only check that
        covers the LAN portal, which never passes through Cloudflare.
        """
        if not settings.submitter_allowlist:
            return True
        return bool(email) and email.lower() in settings.submitter_allowlist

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
        copy["files"] = [
            {
                **item,
                "url": f"/admin/api/submissions/{submission_id}/files/{item['filename']}",
            }
            for item in manifest.get("files", [])
        ]
        return copy

    def receipt(manifest: dict[str, Any]) -> dict[str, Any]:
        """What a submitter gets back: their own batch, with no private URLs."""
        return {
            "id": manifest["id"],
            "title": manifest["title"],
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

    @app.post("/api/submissions", status_code=201)
    async def create_submission(
        request: Request,
        title: Annotated[str, Form()],
        files: Annotated[list[UploadFile] | None, File()] = None,
        notes: Annotated[str, Form()] = "",
        source_url: Annotated[str, Form()] = "",
    ) -> dict[str, Any]:
        """Send recipe material for review.

        Open to anyone with the link unless ``SUBMITTER_ALLOWLIST`` is set, in
        which case the caller must have arrived through Cloudflare Access as one
        of the invited addresses.
        """
        verify_origin(request)
        submitter = request_identity(request)
        if not allows_submitter(submitter):
            raise HTTPException(
                status_code=403, detail="Submissions are limited to invited people"
            )
        if not limiter.allow(client_key(request)):
            raise HTTPException(
                status_code=429,
                detail="Too many submissions from this connection. Try again later.",
            )

        uploads = list(files or [])
        title = title.strip()
        notes = notes.strip()
        if not 2 <= len(title) <= 120:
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
                "submitted_by": submitter,
                "uploaded_at": datetime.now(timezone.utc).isoformat(),
                "files": stored_files,
            }
            save_manifest(manifest)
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
        return {"authenticated": True, "email": identity.email}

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
        return Response(status_code=204)

    return app
