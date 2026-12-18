"""Refer-a-friend. Rewards are paid only once the friend has proved their email (OTP or Google), so fake sign-ups earn nothing."""
from __future__ import annotations

import logging
import secrets

from sqlmodel import Session, func, select

from app import gamify, notify
from app.config import settings
from app.models import User
from app.premium import grant_premium

log = logging.getLogger("cedarville.referral")
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I


def ensure_code(session: Session, user: User) -> str:
    if not user.referral_code:
        while True:
            code = "".join(secrets.choice(ALPHABET) for _ in range(7))
            if not session.exec(select(User).where(User.referral_code == code)).first():
                break
        user.referral_code = code
        session.add(user)
        session.commit()
    return user.referral_code


def attach(session: Session, user: User, code: str | None) -> None:
    """At sign-up: remember who invited this family (if the code is real and not their own)."""
    code = (code or "").strip().upper()[:12]
    if not code:
        return
    inviter = session.exec(select(User).where(User.referral_code == code)).first()
    if inviter and inviter.id != user.id:
        user.referred_by = inviter.id


def rewarded_count(session: Session, inviter_id: int) -> int:
    return session.exec(select(func.count()).select_from(User).where(
        User.referred_by == inviter_id, User.referral_rewarded == True)).one()  # noqa: E712


def reward_if_due(session: Session, user: User) -> bool:
    """Called when a family proves its email. Pays both sides once."""
    if not user.referred_by or user.referral_rewarded or not user.email_verified:
        return False
    inviter = session.get(User, user.referred_by)
    user.referral_rewarded = True
    session.add(user)
    if inviter is None:
        session.commit()
        return False
    # the new family: a Premium welcome gift plus gems
    grant_premium(session, user.id, settings.referral_friend_days, "referral")
    gamify.award_family_gems(session, user, settings.referral_friend_gems)
    # the inviter: gems and Premium days, up to a cap per family
    if rewarded_count(session, inviter.id) <= settings.referral_max_rewards:
        grant_premium(session, inviter.id, settings.referral_referrer_days, "referral")
        gamify.award_family_gems(session, inviter, settings.referral_referrer_gems)
        if inviter.email_reminders is not False and not inviter.email.endswith("@deleted.invalid"):
            notify.send_email(inviter.email, inviter.display_name, "A friend joined Cedarville thanks to you! 🎉", notify.render(
                "You earned a reward!", [f"Hello {inviter.display_name},", "A friend you invited just joined Cedarville Learning.",
                                         f"You and your children got <b>{settings.referral_referrer_gems} 💎</b> and <b>{settings.referral_referrer_days} days of Premium</b>. Thank you for sharing!"],
                "Open the app", settings.app_url, inviter.id), inviter.id)
    session.commit()
    return True
