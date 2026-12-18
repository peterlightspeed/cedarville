"""Email one-time codes (verify email, forgot password), refer-a-friend and the free Premium trial."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlmodel import Session, select

from app import notify, otp, referral
from app.api.auth import NO_PASSWORD, _user_out
from app.config import settings
from app.database import get_session
from app.deps import clear_login_failures, get_current_user, is_premium, rate_limit
from app.models import User
from app.premium import grant_premium
from app.security import create_token, hash_password, password_problem

auth = APIRouter(prefix="/auth", tags=["auth"])
growth = APIRouter(tags=["growth"])


# ------------------------------------------------------------------ verify email
@auth.post("/otp/send", dependencies=[Depends(rate_limit("otpsend", 8))])
def send_verify_code(user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    if user.email_verified:
        return {"already_verified": True}
    if not notify.email_configured():
        raise HTTPException(503, "Email codes are not switched on yet. Please try again soon.")
    code = otp.issue(session, user.email, "verify")
    if code is None:
        raise HTTPException(429, "A code was just sent. Please wait a minute before asking for another.")
    if not notify.send_otp_email(user.email, user.display_name, code, "verify"):
        raise HTTPException(502, "We could not send the email. Please try again in a moment.")
    return {"sent": True}


class CodeIn(BaseModel):
    code: str = Field(min_length=4, max_length=10)


@auth.post("/otp/verify", dependencies=[Depends(rate_limit("otpverify", 15))])
def verify_email(body: CodeIn, user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    if not user.email_verified:
        if not otp.check(session, user.email, "verify", body.code):
            raise HTTPException(400, "That code is not right, or it has expired. Ask for a new one.")
        user.email_verified = True
        session.add(user)
        session.commit()
    rewarded = referral.reward_if_due(session, user)
    notify.welcome_if_due(session, user)
    session.refresh(user)
    return {"user": _user_out(user, session), "referral_rewarded": rewarded,
            "referral_days": settings.referral_friend_days if rewarded else 0}


# ------------------------------------------------------------------ forgot password
class ForgotIn(BaseModel):
    email: EmailStr


@auth.post("/forgot", dependencies=[Depends(rate_limit("forgot", 6))])
def forgot(body: ForgotIn, session: Session = Depends(get_session)) -> dict:
    """Always answers the same way, so nobody can find out which emails have accounts."""
    email = body.email.lower()
    user = session.exec(select(User).where(User.email == email)).first()
    if user and notify.email_configured():
        code = otp.issue(session, email, "reset")
        if code:
            notify.send_otp_email(email, user.display_name, code, "reset")
    return {"ok": True}


class ResetIn(BaseModel):
    email: EmailStr
    code: str = Field(min_length=4, max_length=10)
    new_password: str = Field(min_length=8, max_length=128)


@auth.post("/reset", dependencies=[Depends(rate_limit("reset", 10))])
def reset_password(body: ResetIn, session: Session = Depends(get_session)) -> dict:
    email = body.email.lower()
    problem = password_problem(body.new_password, email)
    if problem:
        raise HTTPException(422, problem)
    user = session.exec(select(User).where(User.email == email)).first()
    if user is None or not otp.check(session, email, "reset", body.code):
        raise HTTPException(400, "That code is not right, or it has expired. Ask for a new one.")
    user.password_hash = hash_password(body.new_password)
    user.password_changed_at = datetime.now(timezone.utc)  # signs out every older session
    user.email_verified = True  # they just proved the inbox
    session.add(user)
    session.commit()
    clear_login_failures(email)
    referral.reward_if_due(session, user)
    notify.welcome_if_due(session, user)
    session.refresh(user)
    return {"token": create_token(user.id), "user": _user_out(user, session)}


# ------------------------------------------------------------------ refer a friend + trial
@growth.get("/referral/me")
def my_referral(user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    code = referral.ensure_code(session, user)
    joined = session.exec(select(User).where(User.referred_by == user.id)).all()
    rewarded = sum(1 for u in joined if u.referral_rewarded)
    return {"code": code, "link": f"{settings.app_url}?ref={code}", "joined": len(joined), "rewarded": rewarded,
            "max_rewards": settings.referral_max_rewards,
            "you_get": {"gems": settings.referral_referrer_gems, "days": settings.referral_referrer_days},
            "friend_gets": {"gems": settings.referral_friend_gems, "days": settings.referral_friend_days},
            "earned_days": min(rewarded, settings.referral_max_rewards) * settings.referral_referrer_days}


@growth.post("/premium/trial", dependencies=[Depends(rate_limit("trial", 5))])
def start_trial(user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    if user.trial_used:
        raise HTTPException(409, "Your free trial has already been used.")
    if is_premium(session, user.id):
        raise HTTPException(409, "You already have Premium. Enjoy! ⭐")
    if not user.email_verified:  # one real inbox per trial
        raise HTTPException(403, "Please confirm your email first, then start your free trial.")
    end = grant_premium(session, user.id, settings.trial_days, "trial")
    user.trial_used = True
    session.add(user)
    session.commit()
    return {"days": settings.trial_days, "premium_until": end.isoformat()}
