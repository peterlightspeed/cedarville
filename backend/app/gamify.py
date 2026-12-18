"""Hearts, gems and streak freezes. Deliberately gentle: this is for children aged 2-11.

  * Hearts (5) are only spent in free practice rounds. The daily quiz, homework and weak-spot practice never cost one.
  * A round is never cut short: if the hearts run out mid-round the child still finishes it.
  * A heart comes back by itself every HEART_MINUTES, and one is earned back by finishing a weak-spot round.
  * Premium families have unlimited hearts.
  * Gems are earned by playing and spent on a full heart refill or a streak freeze (never bought with money).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.models import Child, utcnow

MAX_HEARTS = 5
HEART_MINUTES = 15
REFILL_COST = 10
FREEZE_COST = 20
MAX_FREEZES = 2


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def settle_hearts(child: Child, now: datetime | None = None) -> int:
    """Apply any hearts that refilled while the child was away, and return the current number."""
    now = now or utcnow()
    h = MAX_HEARTS if child.hearts is None else min(MAX_HEARTS, max(0, child.hearts))
    if h >= MAX_HEARTS:
        child.hearts, child.hearts_at = MAX_HEARTS, None
        return MAX_HEARTS
    at = _aware(child.hearts_at) if child.hearts_at else now
    gained = int((now - at).total_seconds() // (HEART_MINUTES * 60))
    if gained > 0:
        h = min(MAX_HEARTS, h + gained)
        at = at + timedelta(minutes=HEART_MINUTES * gained)
    child.hearts, child.hearts_at = h, (None if h >= MAX_HEARTS else at)
    return h


def lose_hearts(child: Child, n: int, now: datetime | None = None) -> int:
    now = now or utcnow()
    before = settle_hearts(child, now)
    after = max(0, before - max(0, n))
    child.hearts = after
    if before >= MAX_HEARTS and after < MAX_HEARTS:
        child.hearts_at = now  # the refill clock starts when the first heart is lost
    return before - after


def add_hearts(child: Child, n: int, now: datetime | None = None) -> None:
    now = now or utcnow()
    h = min(MAX_HEARTS, settle_hearts(child, now) + n)
    child.hearts = h
    if h >= MAX_HEARTS:
        child.hearts_at = None


def seconds_to_next_heart(child: Child, now: datetime | None = None) -> int | None:
    now = now or utcnow()
    if settle_hearts(child, now) >= MAX_HEARTS or not child.hearts_at:
        return None
    return max(0, int(HEART_MINUTES * 60 - (now - _aware(child.hearts_at)).total_seconds()))


def game_state(child: Child, premium: bool) -> dict:
    return {"gems": child.gems or 0, "freezes": child.freezes or 0, "max_freezes": MAX_FREEZES,
            "hearts": MAX_HEARTS if premium else settle_hearts(child), "max_hearts": MAX_HEARTS, "unlimited_hearts": premium,
            "next_heart_in": None if premium else seconds_to_next_heart(child),
            "refill_cost": REFILL_COST, "freeze_cost": FREEZE_COST}


def award_family_gems(session, user, n: int) -> None:
    """Gems for every child in the family; if there is no child yet they wait on the parent for the first profile."""
    from sqlmodel import select
    kids = session.exec(select(Child).where(Child.parent_id == user.id)).all()
    if not kids:
        user.pending_gems = (user.pending_gems or 0) + n
        session.add(user)
    for k in kids:
        k.gems = (k.gems or 0) + n
        session.add(k)
