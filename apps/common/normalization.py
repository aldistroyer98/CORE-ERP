import re


def normalize_code(value: str) -> str:
    return re.sub(r"\s+", "_", value.strip()).upper()


def normalize_spaces(value: str) -> str:
    return " ".join(value.split())


def normalize_document(value: str) -> str:
    return re.sub(r"\s+", "", value.strip()).upper()
