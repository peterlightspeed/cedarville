"""Six-digit one-time codes. Stored as a keyed hash, valid for 10 minutes, 5 tries, one new code a minute."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, delete, select

from app.config import settings
from app.models import EmailOtp, utcnow

TTL_MINUTES, MAX_TRIES, COOLDOWN_SECONDS = 10, 5, 60


def _hash(email: str, purpose: str, code: str) -> str:
    return hmac.new(settings.secret_key.encode(), f"{email}|{purpose}|{code}".encode(), hashlib.sha256).hexdigest()


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def issue(session: Session, email: str, purpose: str) -> str | None:
    """Make a new code, or None if one was sent less than a minute ago."""
    now = datetime.now(timezone.utc)
    last = session.exec(select(EmailOtp).where(EmailOtp.email == email, EmailOtp.purpose == purpose)
                        .order_by(EmailOtp.created_at.desc())).first()
    if last and (now - _aware(last.created_at)).total_seconds() < COOLDOWN_SECONDS:
        return None
    session.exec(delete(EmailOtp).where(EmailOtp.email == email, EmailOtp.purpose == purpose))
    code = f"{secrets.randbelow(1_000_000):06d}"
    session.add(EmailOtp(email=email, purpose=purpose, code_hash=_hash(email, purpose, code),
                         expires_at=now + timedelta(minutes=TTL_MINUTES)))
    session.commit()
    return code


def check(session: Session, email: str, purpose: str, code: str) -> bool:
    row = session.exec(select(EmailOtp).where(EmailOtp.email == email, EmailOtp.purpose == purpose)
                       .order_by(EmailOtp.created_at.desc())).first()
    code = (code or "").strip().replace(" ", "")
    if row is None or _aware(row.expires_at) < datetime.now(timezone.utc) or row.attempts >= MAX_TRIES:
        return False
    row.attempts += 1
    ok = hmac.compare_digest(row.code_hash, _hash(email, purpose, code))
    if ok:
        session.delete(row)
    else:
        session.add(row)
    session.commit()
    return ok
