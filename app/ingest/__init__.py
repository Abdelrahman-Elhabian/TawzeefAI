"""CV ingest package."""

from app.ingest.extract import Extracted, extract_text
from app.ingest.injection import detect_injection, detect_invisible_chars
from app.ingest.mask import detect_identity_leaks, mask_pii, pre_mask_raw_text
from app.ingest.rule_parser import detect_fake_cv_signals, parse_cv_rules
from app.ingest.validate import read_limited_stream, validate_file

__all__ = [
    "Extracted",
    "detect_fake_cv_signals",
    "detect_identity_leaks",
    "detect_injection",
    "detect_invisible_chars",
    "extract_text",
    "mask_pii",
    "parse_cv_rules",
    "pre_mask_raw_text",
    "read_limited_stream",
    "validate_file",
]
