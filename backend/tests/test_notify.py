from datetime import date, timedelta

from sqlmodel import Session

from app import notify
from app.config import settings
from app.database import engine
from app.models import Child, User
from tests.conftest import signup


def test_run_needs_secret(client):
    assert client.post("/api/notify/run").status_code == 403
    settings.cron_secret = "s3cret"
    assert client.post("/api/notify/run", headers={"X-Cron-Secret": "wrong"}).status_code == 403
    r = client.post("/api/notify/run?dry_run=true", headers={"X-Cron-Secret": "s3cret"})
    assert r.status_code == 200 and r.json()["dry_run"] is True


def test_daily_reminder_and_unsubscribe(client):
    h = signup(client, "remind@example.com", "Ada")
    with Session(engine) as s:
        u = s.exec(__import__("sqlmodel").select(User).where(User.email == "remind@example.com")).one()
        u.email_verified = True
        s.add(Child(parent_id=u.id, name="Tolu", age=5, level="nursery", streak=3, last_daily=date.today() - timedelta(days=1)))
        s.commit()
        uid = u.id
        out = notify.run_reminders(s, dry_run=True)
        assert out["would_send"] >= 1
    r = client.get(f"/api/notify/unsubscribe?t={notify.unsubscribe_token(uid)}")
    assert r.status_code == 200
    assert client.get("/api/notify/me", headers=h).json() == {"email_reminders": False}
    assert client.get("/api/notify/unsubscribe?t=bad").status_code == 400


def test_inbox_lists_daily_quiz(client):
    h = signup(client, "bell@example.com", "Bola")
    cid = client.post("/api/children", headers=h, json={"name": "Kemi", "age": 6, "avatar": "🦁"}).json()["id"]
    inbox = client.get("/api/notify/inbox", headers=h).json()
    assert inbox["count"] == 1 and inbox["items"][0]["kind"] == "daily" and inbox["items"][0]["child_id"] == cid
    assert client.get("/api/notify/inbox").status_code == 401


def test_weekly_report_summarises_the_week(client):
    from app.models import Attempt
    signup(client, "weekly@example.com", "Wale")
    with Session(engine) as s:
        u = s.exec(__import__("sqlmodel").select(User).where(User.email == "weekly@example.com")).one()
        u.email_verified = True
        kid = Child(parent_id=u.id, name="Femi", age=7, level="lower", streak=2, last_daily=date.today())
        s.add(kid); s.commit(); s.refresh(kid)
        for subj, c in (("maths", 5), ("english", 2)):
            s.add(Attempt(child_id=kid.id, kind="practice", subject=subj, day=date.today(), total=5, correct=c, stars_earned=c))
        s.commit()
        w = notify.week_summary(s, kid, date.today())
        assert (w["quizzes"], w["stars"], w["accuracy"], w["best"], w["practise"]) == (2, 7, 70, "maths", "english")
        assert "Femi" in notify.render_child_week(s, kid, date.today())
        out = notify.run_reminders(s, dry_run=True, force_weekly=True)
        assert out["weekly_report"] is True and out["would_send"] >= 1


def test_unconfirmed_addresses_get_no_automated_email(client):
    signup(client, "unconfirmed@example.com", "Uche")
    with Session(engine) as s:
        u = s.exec(__import__("sqlmodel").select(User).where(User.email == "unconfirmed@example.com")).one()
        s.add(Child(parent_id=u.id, name="Ugo", age=5, level="nursery"))
        s.commit()
        assert notify._wants_email(u) is False
        u.email_verified = True
        assert notify._wants_email(u) is True
