"""Admin: email many parents at once through Brevo, and export contacts for Brevo's own campaign tool."""
from __future__ import annotations

import csv
import html
import io
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from sqlmodel import Session, func, select

from app import notify
from app.config import settings
from app.database import engine, get_session
from app.deps import is_premium, require_admin
from app.models import Broadcast, NotificationLog, User

log = logging.getLogger("cedarville.broadcast")
router = APIRouter(prefix="/admin", tags=["broadcast"], dependencies=[Depends(require_admin)])
AUDIENCES = {"all": "Every parent", "premium": "Premium families", "free": "Free families", "teachers": "Teachers", "unverified": "Parents who have not confirmed their email"}


def _recipients(session: Session, audience: str) -> list[User]:
    users = [u for u in session.exec(select(User).order_by(User.id)).all()
             if u.email_reminders is not False and not u.email.endswith("@deleted.invalid")]
    if audience == "teachers":
        return [u for u in users if u.teacher_status == "approved"]
    if audience == "unverified":
        return [u for u in users if not u.email_verified]
    if audience in ("premium", "free"):
        want = audience == "premium"
        return [u for u in users if is_premium(session, u.id) == want]
    return users


def _first(u: User) -> str:
    return (u.display_name or "there").split()[0]


def _html(b: Broadcast, u: User) -> str:
    paras = [p.strip() for p in b.body.replace("\r", "").split("\n\n") if p.strip()]
    lines = [f"Hello {html.escape(_first(u))},"] + [html.escape(p).replace("\n", "<br>").replace("{name}", html.escape(_first(u))) for p in paras]
    return notify.render(b.subject, lines, b.button_text or "", b.button_url or "", u.id)


def _send_batch(broadcast_id: int) -> None:
    """Send to people who have not had it yet, up to the daily cap. Safe to run again tomorrow to finish the list."""
    with Session(engine) as session:
        b = session.get(Broadcast, broadcast_id)
        if b is None:
            return
        kind = f"bc{b.id}"
        done = {r.user_id for r in session.exec(select(NotificationLog).where(NotificationLog.kind == kind)).all()}
        sent = 0
        for u in _recipients(session, b.audience):
            if u.id in done:
                continue
            if sent >= settings.broadcast_daily_cap:
                break
            if notify.send_email(u.email, u.display_name, b.subject, _html(b, u), u.id):
                session.add(NotificationLog(user_id=u.id, kind=kind, day=notify.school_today()))
                session.commit()
                sent += 1
        log.info("Broadcast %s: sent %s this run", b.id, sent)


class BroadcastIn(BaseModel):
    subject: str = Field(min_length=3, max_length=150)
    message: str = Field(min_length=5, max_length=5000)
    audience: str = "all"
    button_text: str | None = Field(default=None, max_length=40)
    button_url: str | None = Field(default=None, max_length=300)
    test_only: bool = False

    @field_validator("button_url")
    @classmethod
    def https_only(cls, v: str | None) -> str | None:
        if v and not v.startswith("https://"):
            raise ValueError("The button link must start with https://")
        return v or None


def _progress(session: Session, b: Broadcast) -> dict:
    sent = session.exec(select(func.count()).select_from(NotificationLog).where(NotificationLog.kind == f"bc{b.id}")).one()
    total = len(_recipients(session, b.audience))
    return {"id": b.id, "subject": b.subject, "audience": b.audience, "sent": sent, "total": total,
            "remaining": max(0, total - sent), "created_at": b.created_at.isoformat()}


@router.get("/audience")
def audience(session: Session = Depends(get_session)) -> dict:
    return {"audiences": [{"key": k, "label": v, "count": len(_recipients(session, k))} for k, v in AUDIENCES.items()],
            "daily_cap": settings.broadcast_daily_cap, "email_ready": notify.email_configured()}


@router.post("/broadcast", status_code=201)
def send_broadcast(body: BroadcastIn, tasks: BackgroundTasks, admin: User = Depends(require_admin),
                   session: Session = Depends(get_session)) -> dict:
    if body.audience not in AUDIENCES:
        raise HTTPException(400, "Unknown audience.")
    if not notify.email_configured():
        raise HTTPException(400, "Email is not set up yet. Add BREVO_API_KEY and MAIL_FROM_EMAIL in Render first.")
    b = Broadcast(subject=body.subject.strip(), body=body.message, audience=body.audience, button_text=body.button_text,
                  button_url=body.button_url, created_by=admin.id)
    if body.test_only:
        if not notify.send_email(admin.email, admin.display_name, "[TEST] " + b.subject, _html(b, admin)):
            raise HTTPException(502, "Brevo did not accept the test email. Check the API key and the verified sender.")
        return {"test": True, "sent_to": admin.email}
    session.add(b)
    session.commit()
    session.refresh(b)
    tasks.add_task(_send_batch, b.id)  # runs after the reply, so the page does not wait for hundreds of emails
    return {"started": True, **_progress(session, b)}


@router.get("/broadcasts")
def broadcasts(session: Session = Depends(get_session)) -> dict:
    rows = session.exec(select(Broadcast).order_by(Broadcast.id.desc()).limit(10)).all()
    return {"broadcasts": [_progress(session, b) for b in rows]}


@router.post("/broadcast/{broadcast_id}/continue")
def continue_broadcast(broadcast_id: int, tasks: BackgroundTasks, session: Session = Depends(get_session)) -> dict:
    b = session.get(Broadcast, broadcast_id)
    if b is None:
        raise HTTPException(404, "Not found.")
    if not notify.email_configured():
        raise HTTPException(400, "Email is not set up yet.")
    tasks.add_task(_send_batch, b.id)
    return {"started": True, **_progress(session, b)}


@router.get("/parents.csv")
def parents_csv(session: Session = Depends(get_session)) -> Response:
    """Everyone who has not unsubscribed, ready to import into Brevo > Contacts (then send a Campaign from Brevo itself)."""
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["EMAIL", "FIRSTNAME", "PLAN", "EMAIL_VERIFIED", "SOURCE"])
    for u in _recipients(session, "all"):
        w.writerow([u.email, _first(u), "premium" if is_premium(session, u.id) else "free", "yes" if u.email_verified else "no", u.utm_source or ""])
    return Response(out.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="cedarville-parents.csv"'})
