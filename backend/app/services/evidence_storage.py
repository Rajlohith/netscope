"""Secure on-disk storage and validation for manual payment evidence screenshots.

Files are stored outside any public/static directory at:
    <EVIDENCE_FOLDER>/<owner_id>/<request_id>.<png|jpg>

Client filenames are sanitized and stored only for display — never used in filesystem paths.
Every upload is validated on extension, declared MIME type, size limit (5 MB max),
magic bytes, and actual decoded image format via Pillow.
"""

from __future__ import annotations

import hashlib
import logging
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from flask import current_app
from PIL import Image, UnidentifiedImageError
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

logger = logging.getLogger(__name__)
_CHUNK = 256 * 1024

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"

_EXT_TO_FORMAT = {
    ".png": "PNG",
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
}
_FORMAT_TO_MIME = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
}
_FORMAT_TO_EXT = {
    "PNG": "png",
    "JPEG": "jpg",
}


class EvidenceRejected(Exception):
    """The uploaded screenshot was refused; the message is safe to show to the user."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class StoredEvidence:
    relative_path: str
    display_filename: str
    content_type: str
    size_bytes: int
    sha256: str


def evidence_root() -> Path:
    root = Path(current_app.config["EVIDENCE_FOLDER"]).resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def resolve_evidence_path(relative_path: str) -> Path:
    """Resolve a stored relative path, refusing anything outside ``EVIDENCE_FOLDER``."""
    root = evidence_root()
    full = (root / relative_path).resolve()
    if not full.is_relative_to(root):
        raise ValueError("evidence path escapes the evidence folder")
    return full


def _normalized_extension(filename: str) -> str:
    return Path(filename).suffix.lower()


def _validate_image_file(path: Path, expected_format: str) -> str:
    """Verify magic bytes and decode image header via Pillow."""
    with path.open("rb") as fh:
        header = fh.read(16)

    if expected_format == "PNG" and not header.startswith(_PNG_MAGIC):
        raise EvidenceRejected("File content is not a valid PNG image.")
    if expected_format == "JPEG" and not header.startswith(_JPEG_MAGIC):
        raise EvidenceRejected("File content is not a valid JPEG image.")

    try:
        with Image.open(path) as img:
            actual_format = (img.format or "").upper()
            img.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise EvidenceRejected("Uploaded file is not a valid PNG or JPEG image.") from exc

    if actual_format != expected_format or actual_format not in _FORMAT_TO_MIME:
        raise EvidenceRejected(
            "Image content does not match the file extension. Upload a real PNG, JPG, or JPEG screenshot."
        )
    return actual_format


def save_evidence(
    file_storage: FileStorage,
    owner_id: uuid.UUID,
    request_id: uuid.UUID,
) -> StoredEvidence:
    """Validate and store a payment evidence image securely."""
    raw_name = file_storage.filename or ""
    ext = _normalized_extension(raw_name)
    allowed_exts = tuple(e.lower() for e in current_app.config["ALLOWED_EVIDENCE_EXTENSIONS"])
    if ext not in allowed_exts:
        raise EvidenceRejected("Unsupported screenshot format. Upload a PNG, JPG, or JPEG image.")

    expected_format = _EXT_TO_FORMAT[ext]
    declared_mime = (file_storage.mimetype or "").strip().lower()
    allowed_mimes = set(current_app.config["ALLOWED_EVIDENCE_MIME_TYPES"])
    if declared_mime == "image/jpg":
        declared_mime = "image/jpeg"
    if declared_mime not in allowed_mimes:
        raise EvidenceRejected("Unsupported MIME type. Upload a PNG or JPEG image.")
    if declared_mime != _FORMAT_TO_MIME[expected_format]:
        raise EvidenceRejected("MIME type does not match the image file extension.")

    max_bytes = int(current_app.config["MAX_PAYMENT_EVIDENCE_BYTES"])
    owner_dir = evidence_root() / str(owner_id)
    owner_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    incoming = owner_dir / f".incoming-{uuid.uuid4().hex}"

    digest = hashlib.sha256()
    size = 0
    try:
        with incoming.open("wb") as out:
            while chunk := file_storage.stream.read(_CHUNK):
                size += len(chunk)
                if size > max_bytes:
                    raise EvidenceRejected(
                        f"Screenshot exceeds the {max_bytes // (1024 * 1024)} MB size limit.",
                        413,
                    )
                digest.update(chunk)
                out.write(chunk)

        if size == 0:
            raise EvidenceRejected("Uploaded screenshot is empty.")

        actual_format = _validate_image_file(incoming, expected_format)
        final_ext = _FORMAT_TO_EXT[actual_format]
        final_path = owner_dir / f"{request_id}.{final_ext}"
        os.replace(incoming, final_path)
    except BaseException:
        incoming.unlink(missing_ok=True)
        raise

    display_name = secure_filename(raw_name)[:255] or f"evidence.{final_ext}"
    return StoredEvidence(
        relative_path=f"{owner_id}/{request_id}.{final_ext}",
        display_filename=display_name,
        content_type=_FORMAT_TO_MIME[actual_format],
        size_bytes=size,
        sha256=digest.hexdigest(),
    )


def delete_evidence_file(relative_path: str | None) -> None:
    if not relative_path:
        return
    try:
        resolve_evidence_path(relative_path).unlink(missing_ok=True)
    except ValueError:
        logger.error("Refusing to delete evidence path outside evidence folder: %r", relative_path)
        raise

