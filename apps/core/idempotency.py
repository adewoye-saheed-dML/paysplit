"""Idempotency helper for money-moving POST endpoints."""
import hashlib
import json

from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, transaction
from rest_framework import exceptions
from rest_framework.response import Response

from apps.core.exceptions import IdempotencyConflict
from apps.core.models import IdempotencyRecord


def require_idempotency_key(request) -> str:
    key = (request.headers.get("Idempotency-Key") or "").strip()
    if not key:
        raise exceptions.ValidationError({"Idempotency-Key": "Idempotency-Key header is required."})
    if len(key) > 120:
        raise exceptions.ValidationError({"Idempotency-Key": "Idempotency-Key must be at most 120 characters."})
    return key


def hash_payload(payload) -> str:
    raw = json.dumps(payload, sort_keys=True, default=str).encode()
    return hashlib.sha256(raw).hexdigest()


def run_idempotent(*, request, scope: str, payload, action):
    """Execute `action()` once per (user, scope, Idempotency-Key).

    `action()` must return `(status_code, response_dict)`.
    Replaying the same key with the same payload returns the stored response;
    replaying with a different payload raises 409 IdempotencyConflict.
    """
    key = require_idempotency_key(request)
    req_hash = hash_payload(payload)
    user = request.user

    existing = IdempotencyRecord.objects.filter(user=user, scope=scope, key=key).first()
    if existing:
        if existing.request_hash != req_hash:
            raise IdempotencyConflict()
        return Response(existing.response_body, status=existing.status_code)

    with transaction.atomic():
        # Re-check inside transaction in case of race
        existing = IdempotencyRecord.objects.select_for_update().filter(user=user, scope=scope, key=key).first()
        if existing:
            if existing.request_hash != req_hash:
                raise IdempotencyConflict()
            return Response(existing.response_body, status=existing.status_code)

        status_code, body = action(key)
        serialized_body = json.loads(json.dumps(body, cls=DjangoJSONEncoder))
        try:
            IdempotencyRecord.objects.create(
                user=user,
                scope=scope,
                key=key,
                request_hash=req_hash,
                status_code=status_code,
                response_body=serialized_body,
            )
        except IntegrityError:
            rec = IdempotencyRecord.objects.get(user=user, scope=scope, key=key)
            if rec.request_hash != req_hash:
                raise IdempotencyConflict()
            return Response(rec.response_body, status=rec.status_code)

    return Response(serialized_body, status=status_code)
