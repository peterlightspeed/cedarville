"""Reminder emails through Brevo (https://www.brevo.com), sent over its HTTP API (no extra packages).

Three reminders, each sent at most once per person per day:
  * daily_quiz     parent: "<child> hasn't done today's quiz" (mentions a streak that is about to break)
  * assignment_due parent: homework/quiz due today or tomorrow that their child hasn't submitted
  * teacher_digest teacher: assignments past their due date that some children haven't submitted

Everyone can unsubscribe with one click (signed link in every email). With no BREVO_API_KEY nothing is
sent: the job just reports what it WOULD have sent, so it is safe to run before Brevo is set up.
"""
from __future__ import annotations

import html
import logging
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

import httpx
import jwt
from sqlmodel import Session, select

from app.config import settings
from app.models import (Assignment, AssignmentResult, Attempt, Child, ClassMember, Classroom, NotificationLog, User)

log = logging.getLogger("cedarville.notify")
BREVO_URL = "https://api.brevo.com/v3/smtp/email"


def school_today() -> date:
    """The day exactly as the quiz code counts it (UTC), so reminders never disagree with the streak logic."""
    return date.today()


def email_configured() -> bool:
    return bool(settings.brevo_api_key and settings.mail_from_email)


# ---------------------------------------------------------------- unsubscribe links
def unsubscribe_token(user_id: int) -> str:
    return jwt.encode({"sub": str(user_id), "purpose": "unsub",
                       "exp": datetime.now(timezone.utc) + timedelta(days=365)}, settings.secret_key, algorithm="HS256")


def user_from_unsubscribe_token(token: str) -> int | None:
    try:
        data = jwt.decode(token, settings.secret_key, algorithms=["HS256"])
        return int(data["sub"]) if data.get("purpose") == "unsub" else None
    except Exception:
        return None


def unsubscribe_url(user_id: int) -> str:
    base = settings.api_public_url or "http://localhost:8000"
    return f"{base}/api/notify/unsubscribe?t={unsubscribe_token(user_id)}"


# ---------------------------------------------------------------- email building / sending
def logo_url() -> str:
    return settings.mail_logo_url or (settings.app_url + "icons/school-logo.png")


def shell(title: str, inner: str, preheader: str = "", unsub: str = "") -> str:
    """The one look every Cedarville email shares: logo header, clean card, friendly footer."""
    pre = f'<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:#eef6ff">{html.escape(preheader)}</div>' if preheader else ""
    unsub_html = (f' &nbsp;·&nbsp; <a href="{html.escape(unsub)}" style="color:#6b7280;text-decoration:underline">Unsubscribe</a>' if unsub else "")
    why = "You are receiving this because you have a Cedarville Learning account." if unsub else "This email was sent because of an action on your Cedarville Learning account."
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title></head>
<body style="margin:0;padding:0;background:#eaf3ff;font-family:Arial,Helvetica,sans-serif">{pre}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#eaf3ff"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="width:100%;max-width:600px;background:#ffffff;border-radius:18px;overflow:hidden;box-shadow:0 6px 24px rgba(20,83,45,.12)">
<tr><td align="center" style="background:#14532d;background-image:linear-gradient(135deg,#14532d,#1f7a45);padding:26px 24px 22px">
<img src="{html.escape(logo_url())}" width="72" height="72" alt="Cedarville Private School" style="display:block;border:0;border-radius:36px;background:#ffffff;padding:4px;margin:0 auto 10px">
<div style="color:#ffffff;font-size:20px;font-weight:bold;letter-spacing:.2px">Cedarville Private School</div>
<div style="color:#bbf7d0;font-size:13px;margin-top:4px">Learning made fun 🎈</div></td></tr>
<tr><td style="padding:28px 28px 8px"><h1 style="margin:0 0 16px;font-size:24px;line-height:1.25;color:#14532d">{html.escape(title)}</h1>{inner}</td></tr>
<tr><td style="padding:8px 28px 24px"><div style="border-top:1px solid #e5e7eb;padding-top:14px;font-size:13px;line-height:1.6;color:#6b7280">
Questions? Just reply to this email, or write to <a href="mailto:{html.escape(settings.mail_from_email or 'info@cedarvilleprivateschool.com')}" style="color:#166534">{html.escape(settings.mail_from_email or 'info@cedarvilleprivateschool.com')}</a>.</div></td></tr>
<tr><td align="center" style="background:#f9fafb;padding:16px 20px;font-size:12px;line-height:1.6;color:#6b7280">{why}{unsub_html}<br>
<a href="https://www.cedarvilleprivateschool.com" style="color:#6b7280">www.cedarvilleprivateschool.com</a></td></tr>
</table></td></tr></table></body></html>"""


def render(title: str, lines: list[str], button_text: str, button_url: str, user_id: int, preheader: str = "") -> str:
    body = "".join(f'<p style="margin:0 0 14px;font-size:16px;line-height:1.6;color:#1f2937">{ln}</p>' for ln in lines)
    button = (f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:22px 0 14px"><tr><td align="center" bgcolor="#16a34a" style="border-radius:12px">'
              f'<a href="{html.escape(button_url)}" style="display:inline-block;padding:14px 28px;font-size:16px;font-weight:bold;color:#ffffff;text-decoration:none;border-radius:12px">'
              f'{html.escape(button_text)} &rarr;</a></td></tr></table>') if button_url and button_text else ""
    return shell(title, body + button, preheader or (lines[1] if len(lines) > 1 else title), unsubscribe_url(user_id))


def send_email(to_email: str, to_name: str, subject: str, html_body: str, unsubscribe_user_id: int | None = None) -> bool:
    if not email_configured():
        log.info("[dry-run] would email %s: %s", to_email, subject)
        return False
    payload = {"sender": {"name": settings.mail_from_name, "email": settings.mail_from_email},
               "to": [{"email": to_email, "name": to_name or to_email}], "subject": subject, "htmlContent": html_body}
    if unsubscribe_user_id:  # lets Gmail/Outlook show their own one-click Unsubscribe button
        payload["headers"] = {"List-Unsubscribe": f"<{unsubscribe_url(unsubscribe_user_id)}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}
    try:
        r = httpx.post(BREVO_URL, json=payload, headers={"api-key": settings.brevo_api_key, "accept": "application/json"}, timeout=20)
        if r.status_code >= 300:
            log.error("Brevo rejected email to %s: %s %s", to_email, r.status_code, r.text[:200])
            return False
        return True
    except httpx.HTTPError as exc:
        log.error("Brevo request failed: %s", exc)
        return False


# ---------------------------------------------------------------- the daily job
def _wants_email(u: User | None) -> bool:
    return (bool(u) and u.email_reminders is not False and not u.email.endswith("@deleted.invalid")
            and bool(u.email_verified or settings.email_unverified))  # unconfirmed addresses can bounce, and bounces hurt the account


def _already_sent(session: Session, user_id: int, kind: str, day: date) -> bool:
    return session.exec(select(NotificationLog).where(
        NotificationLog.user_id == user_id, NotificationLog.kind == kind, NotificationLog.day == day)).first() is not None


def _deliver(session: Session, user: User, kind: str, day: date, subject: str, html_body: str, dry_run: bool, out: dict) -> None:
    if _already_sent(session, user.id, kind, day):
        out["skipped_already_sent"] += 1
        return
    if dry_run or not email_configured():
        out["would_send"] += 1
        return
    if send_email(user.email, user.display_name, subject, html_body, user.id):
        session.add(NotificationLog(user_id=user.id, kind=kind, day=day))
        session.commit()
        out["sent"] += 1
    else:
        out["failed"] += 1


def _names(names: list[str]) -> str:
    names = [html.escape(n) for n in names]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def run_reminders(session: Session, dry_run: bool = False, force_weekly: bool = False) -> dict:
    today = school_today()
    app_link = settings.app_url
    out = {"day": today.isoformat(), "email_configured": email_configured(), "dry_run": dry_run,
           "sent": 0, "would_send": 0, "failed": 0, "skipped_already_sent": 0}

    children = session.exec(select(Child)).all()
    by_parent: dict[int, list[Child]] = defaultdict(list)
    for c in children:
        by_parent[c.parent_id].append(c)

    # ---- 1. daily quiz reminder -------------------------------------------------
    for parent_id, kids in by_parent.items():
        parent = session.get(User, parent_id)
        if not _wants_email(parent):
            continue
        todo = [k for k in kids if k.last_daily != today]
        if not todo:
            continue
        at_risk = [k for k in todo if k.streak and k.last_daily == today - timedelta(days=1)]
        lines = [f"Hello {html.escape(parent.display_name)},",
                 f"{_names([k.name for k in todo])} {'has' if len(todo) == 1 else 'have'}n't done today's quiz yet. It takes only a few minutes."]
        if at_risk:
            lines.append("🔥 " + "; ".join(f"{html.escape(k.name)} has a {k.streak}-day streak to keep" for k in at_risk) + ".")
        subject = f"Today's quiz for {', '.join(k.name for k in todo[:2])}{' and more' if len(todo) > 2 else ''}"
        _deliver(session, parent, "daily_quiz", today, subject,
                 render("Time for today's quiz", lines, "Start the quiz", app_link, parent.id), dry_run, out)

    # ---- 2. assignments due today / tomorrow (to parents) ------------------------
    window = [today, today + timedelta(days=1)]
    due = session.exec(select(Assignment).where(Assignment.due_date.in_(window))).all()
    pending: dict[int, list[str]] = defaultdict(list)  # parent_id -> lines
    for a in due:
        member_ids = [m.child_id for m in session.exec(select(ClassMember).where(ClassMember.class_id == a.class_id)).all()]
        done = {r.child_id for r in session.exec(select(AssignmentResult).where(AssignmentResult.assignment_id == a.id)).all()}
        when = "today" if a.due_date == today else "tomorrow"
        for cid in member_ids:
            child = session.get(Child, cid)
            if child and cid not in done:
                pending[child.parent_id].append(f"<b>{html.escape(a.title)}</b> ({html.escape(a.kind)}) for {html.escape(child.name)} is due {when}.")
    for parent_id, lines in pending.items():
        parent = session.get(User, parent_id)
        if _wants_email(parent):
            _deliver(session, parent, "assignment_due", today, "Homework due soon",
                     render("Homework due soon", [f"Hello {html.escape(parent.display_name)},"] + lines, "Open Cedarville Learning", app_link, parent.id),
                     dry_run, out)

    # ---- 3. teacher digest: overdue work with missing submissions ----------------
    classes = {c.id: c for c in session.exec(select(Classroom).where(Classroom.archived == False)).all()}  # noqa: E712
    cutoff = today - timedelta(days=7)
    overdue = session.exec(select(Assignment).where(Assignment.due_date < today, Assignment.due_date >= cutoff)).all()
    digest: dict[int, list[str]] = defaultdict(list)
    for a in overdue:
        cls = classes.get(a.class_id)
        if not cls:
            continue
        member_ids = [m.child_id for m in session.exec(select(ClassMember).where(ClassMember.class_id == a.class_id)).all()]
        done = {r.child_id for r in session.exec(select(AssignmentResult).where(AssignmentResult.assignment_id == a.id)).all()}
        missing = [session.get(Child, cid) for cid in member_ids if cid not in done]
        missing = [c for c in missing if c]
        if missing:
            digest[a.teacher_id].append(f"<b>{html.escape(a.title)}</b> ({html.escape(cls.name)}, due {a.due_date:%d %b}): "
                                        f"{len(missing)} not submitted - {_names([c.name for c in missing[:8]])}{' and more' if len(missing) > 8 else ''}.")
    for teacher_id, lines in digest.items():
        teacher = session.get(User, teacher_id)
        if _wants_email(teacher) and teacher.teacher_status == "approved":
            _deliver(session, teacher, "teacher_digest", today, "Class work not yet submitted",
                     render("Work not yet submitted", [f"Hello {html.escape(teacher.display_name)},"] + lines, "Open teacher tools", app_link, teacher.id),
                     dry_run, out)
    # ---- 4. weekly progress report to parents (one email, one section per child) -----
    out["weekly_report"] = force_weekly or today.weekday() == settings.weekly_report_day
    if out["weekly_report"]:
        for parent_id, kids in by_parent.items():
            parent = session.get(User, parent_id)
            if not _wants_email(parent):
                continue
            blocks = [render_child_week(session, k, today) for k in kids]
            lines = [f"Hello {html.escape(parent.display_name)}, here is how the week went:"] + blocks
            _deliver(session, parent, "weekly", today, "Your child's week at Cedarville",
                     render("Weekly progress", lines, "See full progress", app_link + "#/grownups", parent.id), dry_run, out)
    # ---- 5. invite-and-earn email: once, to engaged families with a confirmed email ------
    out["invite_nudges"] = 0
    if settings.invite_emails and today.weekday() in (1, 3, 5):  # off by default; a few days a week, small batches
        out["invite_nudges"] = send_invite_nudges(session, dry_run, limit=40)
    log.info("Reminder run: %s", out)
    return out


# ---------------------------------------------------------------- in-app inbox (the bell)
def _missing_children(session: Session, a: Assignment) -> list[Child]:
    ids = [m.child_id for m in session.exec(select(ClassMember).where(ClassMember.class_id == a.class_id)).all()]
    done = {r.child_id for r in session.exec(select(AssignmentResult).where(AssignmentResult.assignment_id == a.id)).all()}
    kids = [session.get(Child, cid) for cid in ids if cid not in done]
    return [k for k in kids if k]


def inbox_for_user(session: Session, user: User) -> list[dict]:
    """Live reminders for the bell icon. Nothing is stored: it is worked out fresh each time, so it is never stale."""
    today = school_today()
    items: list[dict] = []
    mine = session.exec(select(Child).where(Child.parent_id == user.id)).all()
    my_ids = {c.id for c in mine}

    # homework for my children: overdue (last 7 days), today, tomorrow
    lo, hi = today - timedelta(days=7), today + timedelta(days=1)
    classes_of = {m.class_id for m in session.exec(select(ClassMember).where(ClassMember.child_id.in_(my_ids))).all()} if my_ids else set()
    if classes_of:
        for a in session.exec(select(Assignment).where(Assignment.class_id.in_(classes_of), Assignment.due_date >= lo, Assignment.due_date <= hi)).all():
            for k in _missing_children(session, a):
                if k.id not in my_ids:
                    continue
                if a.due_date < today:
                    when, rank = f"was due {a.due_date:%d %b}", 0
                elif a.due_date == today:
                    when, rank = "is due today", 1
                else:
                    when, rank = "is due tomorrow", 3
                items.append({"id": f"hw-{a.id}-{k.id}", "kind": "homework", "icon": "📚", "rank": rank, "child_id": k.id,
                              "title": f"{a.title} {when}", "text": f"For {k.name}. Open Class to do it.", "href": "#/class"})
    # today's quiz
    for k in mine:
        if k.last_daily != today:
            risk = bool(k.streak and k.last_daily == today - timedelta(days=1))
            items.append({"id": f"daily-{k.id}-{today.isoformat()}", "kind": "daily", "icon": "🎯", "rank": 2, "child_id": k.id,
                          "title": f"Today's quiz for {k.name}",
                          "text": f"Keep the {k.streak}-day streak going! 🔥" if risk else "5 quick questions, earn stars.", "href": "#/home"})
    # teacher: work not handed in
    if user.teacher_status == "approved":
        for a in session.exec(select(Assignment).where(Assignment.teacher_id == user.id, Assignment.due_date < today, Assignment.due_date >= lo)).all():
            miss = _missing_children(session, a)
            if miss:
                items.append({"id": f"t-{a.id}", "kind": "teacher", "icon": "🧑‍🏫", "rank": 4, "child_id": None,
                              "title": f"{len(miss)} not handed in: {a.title}", "text": ", ".join(c.name for c in miss[:6]) + (" and more" if len(miss) > 6 else ""),
                              "href": "#/teacher"})
    items.sort(key=lambda i: i["rank"])
    return items


# ---------------------------------------------------------------- weekly progress
def week_summary(session: Session, child: Child, today: date) -> dict:
    since = today - timedelta(days=6)
    att = session.exec(select(Attempt).where(Attempt.child_id == child.id, Attempt.day >= since)).all()
    total, correct = sum(a.total for a in att), sum(a.correct for a in att)
    by_subject: dict[str, list[int]] = {}
    for a in att:
        if a.subject in ("mixed", "homework"):
            continue
        t = by_subject.setdefault(a.subject, [0, 0])
        t[0] += a.correct
        t[1] += a.total
    ranked = sorted(((100 * c // max(1, t), k) for k, (c, t) in by_subject.items() if t >= 4), reverse=True)
    hw_done = [r for r in session.exec(select(AssignmentResult).where(AssignmentResult.child_id == child.id)).all()
               if r.submitted_at.date() >= since]
    return {"quizzes": len(att), "days_active": len({a.day for a in att}), "stars": sum(a.stars_earned for a in att),
            "accuracy": round(100 * correct / total) if total else None, "streak": child.streak,
            "best": ranked[0][1] if ranked else None, "practise": ranked[-1][1] if len(ranked) > 1 and ranked[-1][0] < 70 else None,
            "homework_done": len(hw_done)}


def render_child_week(session: Session, child: Child, today: date) -> str:
    w = week_summary(session, child, today)
    name = html.escape(child.name)
    head = f'<div style="font-size:18px;font-weight:bold;color:#14532d;margin-top:8px">{html.escape(child.avatar)} {name}</div>'
    if not w["quizzes"]:
        return head + f"<p style='margin:4px 0 12px'>{name} did not play this week. Even one 5-minute quiz today starts a new streak.</p>"
    rows = [("Days played", f'{w["days_active"]} of 7'), ("Quizzes finished", str(w["quizzes"])), ("Stars earned", f'{w["stars"]} ⭐'),
            ("Answers correct", f'{w["accuracy"]}%'), ("Current streak", f'{w["streak"]} 🔥')]
    if w["homework_done"]:
        rows.append(("Homework handed in", str(w["homework_done"])))
    table = "".join(f'<tr><td style="padding:4px 12px 4px 0;color:#6b7280">{k}</td><td style="padding:4px 0"><b>{v}</b></td></tr>' for k, v in rows)
    tips = []
    if w["best"]:
        tips.append(f"Strongest subject: <b>{html.escape(w['best'])}</b> 🌟")
    if w["practise"]:
        tips.append(f"Worth more practice: <b>{html.escape(w['practise'])}</b>")
    return head + f'<table style="font-size:15px;margin:4px 0">{table}</table>' + "".join(f"<p style='margin:2px 0 12px'>{t}</p>" for t in tips)


# ---------------------------------------------------------------- one-time codes (OTP) by email
def send_otp_email(to_email: str, to_name: str, code: str, purpose: str) -> bool:
    what = "confirm your email address" if purpose == "verify" else "reset your password"
    inner = (f'<p style="font-size:16px;line-height:1.6;color:#1f2937;margin:0 0 8px">Use this code to {what}:</p>'
             f'<p style="font-size:38px;letter-spacing:8px;font-weight:bold;color:#14532d;margin:8px 0 16px;background:#f0fdf4;border-radius:12px;padding:14px;text-align:center">{html.escape(code)}</p>'
             '<p style="font-size:14px;line-height:1.6;color:#6b7280;margin:0 0 14px">It works for 10 minutes. If you did not ask for it, you can ignore this email: nothing will change.</p>')
    body = shell("Your code", inner, f"Your Cedarville code is {code}")
    return send_email(to_email, to_name, f"{code} is your Cedarville code", body)


# ---------------------------------------------------------------- welcome + invite-and-earn emails
def _ever_sent(session: Session, user_id: int, kind: str) -> bool:
    return session.exec(select(NotificationLog).where(NotificationLog.user_id == user_id, NotificationLog.kind == kind)).first() is not None


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def welcome_if_due(session: Session, user: User) -> bool:
    """Sent once, only after the address is proved with a one-time code (or Google), never to an unchecked address."""
    if not user.email_verified or not _wants_email(user) or _ever_sent(session, user.id, "welcome"):
        return False
    first = html.escape((user.display_name or "there").split()[0])
    lines = [f"Hello {first}, welcome to Cedarville Learning! 🎉",
             "Here is the fastest way to get going:",
             "<b>1.</b> Add your child's first name and age (no full names, no photos).",
             "<b>2.</b> Open today's 5-question quiz. It takes just a few minutes and earns stars ⭐ and gems 💎.",
             "<b>3.</b> Come back every day to grow the streak 🔥. We will send a gentle reminder and a short weekly progress note.",
             f"🎁 <b>Share and earn:</b> invite another family from the Grown-ups area. When they join, you both get free Premium days and gems."]
    ok = send_email(user.email, user.display_name, "Welcome to Cedarville Learning 🎈",
                    render("Welcome aboard!", lines, "Open Cedarville Learning", settings.app_url, user.id), user.id)
    if ok:
        session.add(NotificationLog(user_id=user.id, kind="welcome", day=school_today()))
        session.commit()
    return ok


def send_invite_nudges(session: Session, dry_run: bool, limit: int = 40) -> int:
    """One email, ever, to families who already use the app: invite friends, earn Premium days and gems."""
    from app import referral  # local import: referral imports this module
    today, count = school_today(), 0
    for u in session.exec(select(User).where(User.email_verified == True).order_by(User.id)).all():  # noqa: E712
        if count >= limit:
            break
        if not _wants_email(u) or _ever_sent(session, u.id, "invite_nudge"):
            continue
        if (datetime.now(timezone.utc) - _aware(u.created_at)).days < 3:
            continue  # let them settle in first
        kids = [k.id for k in session.exec(select(Child).where(Child.parent_id == u.id)).all()]
        if not kids or session.exec(select(Attempt).where(Attempt.child_id.in_(kids))).first() is None:
            continue  # only families who have actually played
        if session.exec(select(User).where(User.referred_by == u.id)).first():
            continue  # already inviting friends
        count += 1
        if dry_run or not email_configured():
            continue
        link = f"{settings.app_url}?ref={referral.ensure_code(session, u)}"
        first = html.escape((u.display_name or "there").split()[0])
        lines = [f"Hello {first},", "Is your child enjoying Cedarville Learning? Share it with a friend's family and you both win:",
                 f"🎁 <b>You get</b> {settings.referral_referrer_days} days of Premium and {settings.referral_referrer_gems} 💎 for every child, for each friend who joins.",
                 f"🎁 <b>Your friend gets</b> {settings.referral_friend_days} days of Premium and {settings.referral_friend_gems} 💎.",
                 "Your personal invite link is below. Send it on WhatsApp, or find it any time in the Grown-ups area."]
        if send_email(u.email, u.display_name, "Share Cedarville and earn free Premium 🎁", render("Invite a friend, earn a reward", lines, "Get my invite link", link, u.id), u.id):
            session.add(NotificationLog(user_id=u.id, kind="invite_nudge", day=today))
            session.commit()
    return count
