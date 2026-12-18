"""Reminder emails: scheduler endpoint, one-click unsubscribe, and per-user preference."""
from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlmodel import Session

from app import notify
from app.config import settings
from app.database import get_session
from app.deps import get_current_user, require_admin
from app.models import User

router = APIRouter(tags=["notify"], prefix="/notify")


@router.post("/run")
def run(dry_run: bool = Query(False), weekly: bool = Query(False), x_cron_secret: str = Header(default=""), session: Session = Depends(get_session)) -> dict:
    """Called once a day by the scheduler (GitHub Actions). Needs the CRON_SECRET header."""
    if not settings.cron_secret or not hmac.compare_digest(x_cron_secret, settings.cron_secret):
        raise HTTPException(403, "Forbidden.")
    return notify.run_reminders(session, dry_run=dry_run, force_weekly=weekly)


@router.post("/test")
def test_email(admin: User = Depends(require_admin)) -> dict:
    """Admin only: sends one sample email to yourself so you can check Brevo is set up."""
    if not notify.email_configured():
        raise HTTPException(400, "Set BREVO_API_KEY and MAIL_FROM_EMAIL in Render first.")
    body = notify.render("Reminders are working", ["This is a test email from your Cedarville Learning server."],
                         "Open the app", settings.app_url, admin.id)
    ok = notify.send_email(admin.email, admin.display_name, "Cedarville test email", body)
    if not ok:
        raise HTTPException(502, "Brevo did not accept the email. Check the API key and that the sender is verified.")
    return {"sent_to": admin.email}


@router.get("/inbox")
def inbox(user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    items = notify.inbox_for_user(session, user)
    return {"count": len(items), "items": items[:20]}


class Prefs(BaseModel):
    email_reminders: bool


@router.get("/me")
def my_prefs(user: User = Depends(get_current_user)) -> dict:
    return {"email_reminders": user.email_reminders is not False}


@router.put("/me")
def set_prefs(body: Prefs, user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    user.email_reminders = body.email_reminders
    session.add(user)
    session.commit()
    return {"email_reminders": user.email_reminders}


@router.post("/unsubscribe")
def unsubscribe_one_click(t: str = Query(""), session: Session = Depends(get_session)) -> dict:
    """Gmail/Outlook's own Unsubscribe button posts here."""
    uid = notify.user_from_unsubscribe_token(t)
    user = session.get(User, uid) if uid else None
    if not user:
        raise HTTPException(400, "Invalid link.")
    user.email_reminders = False
    session.add(user)
    session.commit()
    return {"ok": True}


@router.get("/unsubscribe", response_class=HTMLResponse)
def unsubscribe(t: str = Query(""), session: Session = Depends(get_session)) -> HTMLResponse:
    uid = notify.user_from_unsubscribe_token(t)
    user = session.get(User, uid) if uid else None
    if not user:
        return HTMLResponse("<h3>This unsubscribe link is not valid.</h3>", status_code=400)
    user.email_reminders = False
    session.add(user)
    session.commit()
    return HTMLResponse("<body style='font-family:Arial;text-align:center;padding:48px'><h2>You are unsubscribed</h2>"
                        "<p>You will no longer get reminder emails from Cedarville Learning.</p></body>")
