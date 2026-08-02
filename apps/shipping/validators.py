from pathlib import Path, PurePath
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError

ALLOWED_EVIDENCE_TYPES = {
    ".pdf": ("application/pdf",),
    ".jpg": ("image/jpeg",),
    ".jpeg": ("image/jpeg",),
    ".png": ("image/png",),
}


def _has_valid_signature(extension: str, header: bytes) -> bool:
    if extension == ".pdf":
        return header.startswith(b"%PDF-")
    if extension in {".jpg", ".jpeg"}:
        return header.startswith(b"\xff\xd8\xff")
    if extension == ".png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    return False


def validate_delivery_evidence_file(uploaded_file) -> None:
    raw_name = str(uploaded_file.name)
    normalized_name = raw_name.replace("\\", "/")
    if (
        PurePath(raw_name).name != raw_name
        or "/" in normalized_name
        or ".." in normalized_name
        or "\x00" in normalized_name
    ):
        raise ValidationError("El nombre del archivo no es seguro.")

    extension = Path(raw_name).suffix.lower()
    allowed_mimes = ALLOWED_EVIDENCE_TYPES.get(extension)
    if not allowed_mimes:
        raise ValidationError("Solo se admiten archivos PDF, JPG, JPEG o PNG.")

    maximum_bytes = settings.DELIVERY_EVIDENCE_MAX_SIZE_MB * 1024 * 1024
    if uploaded_file.size <= 0 or uploaded_file.size > maximum_bytes:
        raise ValidationError(
            f"El archivo debe pesar como máximo {settings.DELIVERY_EVIDENCE_MAX_SIZE_MB} MB."
        )

    binary_file = getattr(uploaded_file, "file", uploaded_file)
    content_type = (
        getattr(uploaded_file, "content_type", "") or getattr(binary_file, "content_type", "") or ""
    ).lower()
    if content_type not in allowed_mimes:
        raise ValidationError("El tipo MIME no coincide con la extensión permitida.")

    current_position = binary_file.tell()
    try:
        binary_file.seek(0)
        header = binary_file.read(16)
    finally:
        binary_file.seek(current_position)
    if not _has_valid_signature(extension, header):
        raise ValidationError("La firma binaria no coincide con el tipo de archivo.")


def delivery_evidence_upload_to(instance, filename: str) -> str:
    extension = Path(filename).suffix.lower()
    return f"delivery_evidence/{instance.shipment_id}/{uuid4().hex}{extension}"
