"""Recipe-image submission service for the cookbook.

Two surfaces, deliberately separated:

*Public* — anyone with the link can read the submit page and send photos.
Submitting must never require a login, so nothing here consults an identity
header:

    GET  /api/health
    POST /api/submissions

The write is protected against cross-site posts by the ``Origin`` check, and
against trivial abuse by a per-client rate limit.

*Admin* — reviewing, reading, and deleting submissions stays private. These
routes live under ``/admin/`` rather than ``/api/`` so the Cloudflare Access
rule that already protects the review page covers them too, with no separate
path to remember:

    GET    /admin/api/session
    GET    /admin/api/submissions
    GET    /admin/api/submissions/{id}/images/{filename}
    DELETE /admin/api/submissions/{id}/images/{filename}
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


MAX_IMAGES = 20
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_TOTAL_BYTES = 90 * 1024 * 1024
SUBMISSION_ID_PATTERN = re.compile(r"^[a-f0-9]{32}$")
ALLOWED_IMAGE_FORMATS = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "WEBP": ("webp", "image/webp"),
}

Image.MAX_IMAGE_PIXELS = 50_000_000
warnings.simplefilter("error", Image.DecompressionBombWarning)


@dataclass(frozen=True)
class Settings:
    upload_root: Path
    allowed_origins: tuple[str, ...]
    submissions_per_window: int = 5
    rate_limit_window_seconds: int = 600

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
        return cls(
            upload_root=Path(os.environ.get("UPLOAD_ROOT", "/data/uploads")).resolve(),
            allowed_origins=origins,
            submissions_per_window=int(os.environ.get("SUBMISSIONS_PER_WINDOW", "5")),
            rate_limit_window_seconds=int(
                os.environ.get("RATE_LIMIT_WINDOW_SECONDS", "600")
            ),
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

    def require_admin_identity(request: Request) -> AccessIdentity:
        """Identity for the private surface. Fails closed.

        Cloudflare Access injects this header for signed-in users. Its absence
        means the request did not come through Access, so it is refused rather
        than defaulted to something trusted.
        """
        email = request.headers.get("cf-access-authenticated-user-email", "").strip()
        if not email:
            raise HTTPException(status_code=403, detail="Administrator access is required")
        return AccessIdentity(
            email=email,
            subject=request.headers.get("cf-access-user-id", "").strip(),
        )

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
        """Manifest for the review queue, carrying private image URLs."""
        submission_id = manifest["id"]
        copy = dict(manifest)
        copy["images"] = [
            {
                **image,
                "url": f"/admin/api/submissions/{submission_id}/images/{image['filename']}",
            }
            for image in manifest.get("images", [])
        ]
        return copy

    def receipt(manifest: dict[str, Any]) -> dict[str, Any]:
        """What a submitter gets back: their own batch, with no private URLs."""
        return {
            "id": manifest["id"],
            "title": manifest["title"],
            "uploaded_at": manifest["uploaded_at"],
            "images": [dict(image) for image in manifest.get("images", [])],
        }

    async def persist_image(
        upload: UploadFile,
        target: Path,
        position: int,
        total_bytes: int,
    ) -> tuple[dict[str, Any], int]:
        original_name = Path(upload.filename or "image").name[:180]
        temporary_path = target / f".{position:02d}.upload"
        image_bytes = 0

        with temporary_path.open("wb") as destination:
            while chunk := await upload.read(1024 * 1024):
                image_bytes += len(chunk)
                total_bytes += len(chunk)
                if image_bytes > MAX_IMAGE_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"{original_name} exceeds the 15 MB image limit",
                    )
                if total_bytes > MAX_TOTAL_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="The upload exceeds the 90 MB batch limit",
                    )
                destination.write(chunk)

        if image_bytes == 0:
            raise HTTPException(status_code=400, detail=f"{original_name} is empty")

        try:
            with Image.open(temporary_path) as image:
                image.verify()
                image_format = image.format
            with Image.open(temporary_path) as image:
                width, height = image.size
        except (
            UnidentifiedImageError,
            OSError,
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
        ) as exc:
            raise HTTPException(
                status_code=400, detail=f"{original_name} is not a valid image"
            ) from exc

        if image_format not in ALLOWED_IMAGE_FORMATS:
            raise HTTPException(
                status_code=415,
                detail=f"{original_name} must be a JPEG, PNG, or WebP image",
            )

        extension, media_type = ALLOWED_IMAGE_FORMATS[image_format]
        stored_name = f"{position:02d}-{uuid.uuid4().hex[:12]}.{extension}"
        temporary_path.replace(target / stored_name)

        return (
            {
                "filename": stored_name,
                "original_name": original_name,
                "content_type": media_type,
                "size": image_bytes,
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
        images: Annotated[list[UploadFile], File()],
        notes: Annotated[str, Form()] = "",
    ) -> dict[str, Any]:
        """Public: send recipe photos for review. No sign-in required."""
        verify_origin(request)
        if not limiter.allow(client_key(request)):
            raise HTTPException(
                status_code=429,
                detail="Too many submissions from this connection. Try again later.",
            )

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
        if not 1 <= len(images) <= MAX_IMAGES:
            raise HTTPException(
                status_code=422, detail=f"Select between 1 and {MAX_IMAGES} images"
            )

        submission_id = uuid.uuid4().hex
        target = submission_directory(submission_id)
        target.mkdir(mode=0o700)
        stored_images: list[dict[str, Any]] = []
        total_bytes = 0

        try:
            for position, upload in enumerate(images, start=1):
                stored_image, total_bytes = await persist_image(
                    upload, target, position, total_bytes
                )
                stored_images.append(stored_image)

            manifest = {
                "id": submission_id,
                "title": title,
                "notes": notes,
                "uploaded_at": datetime.now(timezone.utc).isoformat(),
                "images": stored_images,
            }
            save_manifest(manifest)
            return receipt(manifest)
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            raise
        finally:
            for upload in images:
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

    @app.get("/admin/api/submissions/{submission_id}/images/{filename}")
    async def get_image(
        submission_id: str,
        filename: str,
        _: AccessIdentity = Depends(require_admin_identity),
    ) -> FileResponse:
        manifest = load_manifest(submission_id)
        image = next(
            (item for item in manifest["images"] if item["filename"] == filename), None
        )
        if image is None:
            raise HTTPException(status_code=404, detail="Image not found")
        image_path = submission_directory(submission_id) / image["filename"]
        if not image_path.is_file():
            raise HTTPException(status_code=404, detail="Image not found")
        return FileResponse(image_path, media_type=image["content_type"])

    @app.delete("/admin/api/submissions/{submission_id}/images/{filename}")
    async def delete_image(
        submission_id: str,
        filename: str,
        request: Request,
        _: AccessIdentity = Depends(require_admin_identity),
    ) -> dict[str, Any]:
        verify_origin(request)
        manifest = load_manifest(submission_id)
        image = next(
            (item for item in manifest["images"] if item["filename"] == filename), None
        )
        if image is None:
            raise HTTPException(status_code=404, detail="Image not found")
        (submission_directory(submission_id) / image["filename"]).unlink(missing_ok=True)
        manifest["images"] = [
            item for item in manifest["images"] if item["filename"] != filename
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
