"""Security primitives package."""

from app.security.audit import log_event, redact_details, verify_audit_chain, write_checkpoint
from app.security.idempotency import (
    IdempotencyConflict,
    check_origin_allowed,
    hash_request_payload,
    lookup_idempotency,
    save_idempotency,
)
from app.security.passwords import hash_password, needs_rehash, verify_password
from app.security.ratelimit import PostgresRateLimiter
from app.security.sessions import (
    IssuedSession,
    create_session,
    hash_token,
    revoke_all_user_sessions,
    revoke_session,
    validate_session,
    verify_csrf_token,
)
from app.security.totp import (
    build_provisioning_uri,
    consume_recovery_code,
    generate_recovery_codes,
    generate_totp_secret,
    store_totp_secret,
    verify_totp_with_replay_guard,
)

__all__ = [
    "IdempotencyConflict",
    "IssuedSession",
    "PostgresRateLimiter",
    "build_provisioning_uri",
    "check_origin_allowed",
    "consume_recovery_code",
    "create_session",
    "generate_recovery_codes",
    "generate_totp_secret",
    "hash_password",
    "hash_request_payload",
    "hash_token",
    "log_event",
    "lookup_idempotency",
    "needs_rehash",
    "redact_details",
    "revoke_all_user_sessions",
    "revoke_session",
    "save_idempotency",
    "store_totp_secret",
    "validate_session",
    "verify_audit_chain",
    "verify_csrf_token",
    "verify_password",
    "verify_totp_with_replay_guard",
    "write_checkpoint",
]
