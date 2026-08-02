from io import BytesIO
from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError
from django.test import override_settings

from apps.shipping.models import DeliveryEvidence
from apps.shipping.validators import (
    delivery_evidence_upload_to,
    validate_delivery_evidence_file,
)


class EvidenceUpload(BytesIO):
    def __init__(self, *, name, content_type, content):
        super().__init__(content)
        self.name = name
        self.content_type = content_type
        self.size = len(content)


@pytest.mark.parametrize(
    ("name", "content_type", "content"),
    (
        ("proof.pdf", "application/pdf", b"%PDF-1.7\nvalid-test-pdf"),
        ("proof.jpg", "image/jpeg", b"\xff\xd8\xff\xe0valid-test-jpeg"),
        ("proof.jpeg", "image/jpeg", b"\xff\xd8\xff\xe1valid-test-jpeg"),
        ("proof.png", "image/png", b"\x89PNG\r\n\x1a\nvalid-test-png"),
    ),
)
def test_delivery_evidence_accepts_each_allowed_signature(name, content_type, content):
    upload = EvidenceUpload(name=name, content_type=content_type, content=content)

    validate_delivery_evidence_file(upload)

    assert upload.tell() == 0


@pytest.mark.parametrize(
    "name",
    (
        "proof.html",
        "proof.js",
        "proof.exe",
        "proof.sh",
        "proof.svg",
        "proof.txt",
        "proof",
    ),
)
def test_delivery_evidence_rejects_unsafe_extensions(name):
    upload = EvidenceUpload(
        name=name,
        content_type="application/octet-stream",
        content=b"not-an-allowed-document",
    )

    with pytest.raises(ValidationError, match="PDF, JPG, JPEG o PNG"):
        validate_delivery_evidence_file(upload)


@pytest.mark.parametrize(
    ("name", "content_type", "content"),
    (
        ("proof.pdf", "text/html", b"%PDF-1.7\ncontent"),
        ("proof.jpg", "image/png", b"\xff\xd8\xffcontent"),
        ("proof.png", "application/octet-stream", b"\x89PNG\r\n\x1a\ncontent"),
        ("proof.pdf", "", b"%PDF-1.7\ncontent"),
    ),
)
def test_delivery_evidence_rejects_mime_mismatch(name, content_type, content):
    upload = EvidenceUpload(name=name, content_type=content_type, content=content)

    with pytest.raises(ValidationError, match="MIME"):
        validate_delivery_evidence_file(upload)


@pytest.mark.parametrize(
    ("name", "content_type", "content"),
    (
        ("spoofed.pdf", "application/pdf", b"<html><script>alert(1)</script></html>"),
        ("spoofed.jpg", "image/jpeg", b"MZ\x90\x00executable"),
        ("spoofed.png", "image/png", b"#!/bin/sh\necho unsafe"),
    ),
)
def test_delivery_evidence_rejects_content_with_invalid_signature(name, content_type, content):
    upload = EvidenceUpload(name=name, content_type=content_type, content=content)

    with pytest.raises(ValidationError, match="firma binaria"):
        validate_delivery_evidence_file(upload)


@override_settings(DELIVERY_EVIDENCE_MAX_SIZE_MB=1)
def test_delivery_evidence_rejects_empty_and_oversized_files():
    empty = EvidenceUpload(name="empty.pdf", content_type="application/pdf", content=b"")
    oversized = EvidenceUpload(
        name="large.pdf",
        content_type="application/pdf",
        content=b"%PDF-1.7\n" + b"x" * (1024 * 1024),
    )

    with pytest.raises(ValidationError, match="1 MB"):
        validate_delivery_evidence_file(empty)
    with pytest.raises(ValidationError, match="1 MB"):
        validate_delivery_evidence_file(oversized)


@pytest.mark.parametrize(
    "name",
    (
        "../proof.pdf",
        "..\\proof.pdf",
        "folder/proof.pdf",
        "folder\\proof.pdf",
        "/absolute/proof.pdf",
        "C:\\temp\\proof.pdf",
        "proof\x00.pdf",
    ),
)
def test_delivery_evidence_rejects_path_traversal_and_unsafe_names(name):
    upload = EvidenceUpload(
        name=name,
        content_type="application/pdf",
        content=b"%PDF-1.7\ncontent",
    )

    with pytest.raises(ValidationError, match="nombre del archivo no es seguro"):
        validate_delivery_evidence_file(upload)


def test_delivery_evidence_storage_path_discards_original_name_and_keeps_extension():
    instance = SimpleNamespace(shipment_id=73)

    first = delivery_evidence_upload_to(instance, "customer-real-name.PDF")
    second = delivery_evidence_upload_to(instance, "customer-real-name.PDF")

    assert first.startswith("delivery_evidence/73/")
    assert first.endswith(".pdf")
    assert "customer-real-name" not in first
    assert first != second
    assert ".." not in first


def test_delivery_evidence_requires_file_or_reference_and_allows_reference_only():
    evidence = DeliveryEvidence(
        shipment_id=1,
        evidence_type=DeliveryEvidence.EvidenceType.RECEIPT,
        uploaded_by_id=1,
    )
    with pytest.raises(ValidationError, match="archivo o registrar una referencia"):
        evidence.clean()

    evidence.reference_text = "Constancia externa REF-001"
    evidence.clean()


def test_delivery_evidence_cannot_be_saved_outside_the_service():
    evidence = DeliveryEvidence(
        shipment_id=1,
        evidence_type=DeliveryEvidence.EvidenceType.OTHER,
        reference_text="Referencia externa",
        uploaded_by_id=1,
    )

    with pytest.raises(ValidationError, match="inmutable"):
        evidence.save()
