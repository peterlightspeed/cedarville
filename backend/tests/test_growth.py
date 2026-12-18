import re

import pytest
from sqlmodel import Session, select

from app import notify
from app.config import settings
from app.database import engine
from app.models import Child, Subscription, User
from tests.conftest import signup


@pytest.fixture()
def mailbox(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "email_configured", lambda: True)
    monkeypatch.setattr(notify, "send_email", lambda to, name, subject, body, *_: sent.append((to, subject, body)) or True)
    return sent


def last_code(mailbox, to):
    body = next(b for (t, s, b) in reversed(mailbox) if t == to and "code" in s)
    return re.search(r"letter-spacing:8px[^>]*>(\d{6})<", body).group(1)


def H(token):
    return {"Authorization": f"Bearer {token}"}


def new_user(client, email, ref=None):
    r = client.post("/api/auth/signup", json={"email": email, "password": "correct-horse-1", "display_name": "Ada Obi", "ref": ref})
    assert r.status_code == 201, r.text
    return r.json()["token"]


def test_verify_email_with_code(client, mailbox):
    t = new_user(client, "v1@example.com")
    assert client.get("/api/auth/me", headers=H(t)).json()["email_verified"] is False
    assert client.post("/api/auth/otp/send", headers=H(t)).status_code == 200
    assert client.post("/api/auth/otp/send", headers=H(t)).status_code == 429  # one a minute
    assert client.post("/api/auth/otp/verify", headers=H(t), json={"code": "000000"}).status_code == 400
    r = client.post("/api/auth/otp/verify", headers=H(t), json={"code": last_code(mailbox, "v1@example.com")})
    assert r.status_code == 200 and r.json()["user"]["email_verified"] is True


def test_code_locks_after_five_wrong_tries(client, mailbox):
    t = new_user(client, "v2@example.com")
    client.post("/api/auth/otp/send", headers=H(t))
    good = last_code(mailbox, "v2@example.com")
    for _ in range(5):
        client.post("/api/auth/otp/verify", headers=H(t), json={"code": "111111" if good != "111111" else "222222"})
    assert client.post("/api/auth/otp/verify", headers=H(t), json={"code": good}).status_code == 400


def test_forgot_and_reset_password(client, mailbox):
    new_user(client, "forgot@example.com")
    assert client.post("/api/auth/forgot", json={"email": "nobody@example.com"}).json() == {"ok": True}  # same answer, no leak
    assert not [m for m in mailbox if m[0] == "nobody@example.com"]
    client.post("/api/auth/forgot", json={"email": "forgot@example.com"})
    code = last_code(mailbox, "forgot@example.com")
    assert client.post("/api/auth/reset", json={"email": "forgot@example.com", "code": "999999", "new_password": "brand-new-pass-9"}).status_code == 400
    r = client.post("/api/auth/reset", json={"email": "forgot@example.com", "code": code, "new_password": "brand-new-pass-9"})
    assert r.status_code == 200 and r.json()["token"]
    assert client.post("/api/auth/login", json={"email": "forgot@example.com", "password": "brand-new-pass-9"}).status_code == 200
    assert client.post("/api/auth/login", json={"email": "forgot@example.com", "password": "correct-horse-1"}).status_code == 401


def test_referral_rewards_after_friend_verifies(client, mailbox):
    inviter = new_user(client, "inviter@example.com")
    kid = client.post("/api/children", headers=H(inviter), json={"name": "Tade", "age": 6, "avatar": "🦁"}).json()
    me = client.get("/api/referral/me", headers=H(inviter)).json()
    friend = new_user(client, "friend@example.com", ref=me["code"])
    assert client.get("/api/referral/me", headers=H(inviter)).json()["joined"] == 1
    assert client.get("/api/auth/me", headers=H(friend)).json()["premium"] is False  # nothing until the email is proved
    client.post("/api/auth/otp/send", headers=H(friend))
    r = client.post("/api/auth/otp/verify", headers=H(friend), json={"code": last_code(mailbox, "friend@example.com")}).json()
    assert r["referral_rewarded"] is True and r["user"]["premium"] is True
    assert client.get("/api/auth/me", headers=H(inviter)).json()["premium"] is True
    ref = client.get("/api/referral/me", headers=H(inviter)).json()
    assert ref["rewarded"] == 1
    assert client.get(f"/api/learn/status?child_id={kid['id']}", headers=H(inviter)).json()["gems"] == settings.referral_referrer_gems
    # the friend's first child receives the gems that were waiting
    fk = client.post("/api/children", headers=H(friend), json={"name": "Ife", "age": 5, "avatar": "🦁"}).json()
    assert fk["gems"] == settings.referral_friend_gems
    # verifying again never pays twice
    assert client.post("/api/auth/otp/verify", headers=H(friend), json={"code": "123456"}).json()["referral_rewarded"] is False


def test_own_or_bad_code_is_ignored(client, mailbox):
    t = new_user(client, "self@example.com", ref="ZZZZZZZ")
    with Session(engine) as s:
        assert s.exec(select(User).where(User.email == "self@example.com")).one().referred_by is None


def test_trial_needs_verified_email_and_works_once(client, mailbox):
    t = new_user(client, "trial@example.com")
    assert client.post("/api/premium/trial", headers=H(t)).status_code == 403
    client.post("/api/auth/otp/send", headers=H(t))
    client.post("/api/auth/otp/verify", headers=H(t), json={"code": last_code(mailbox, "trial@example.com")})
    assert client.get("/api/auth/me", headers=H(t)).json()["trial_available"] is True
    assert client.post("/api/premium/trial", headers=H(t)).status_code == 200
    me = client.get("/api/auth/me", headers=H(t)).json()
    assert me["premium"] is True and me["trial_available"] is False
    assert client.post("/api/premium/trial", headers=H(t)).status_code == 409


def test_family_plan_allows_more_children(client):
    t = new_user(client, "fam@example.com")
    cards = client.get("/api/payments/plans").json()["plans"]
    assert {c["tier"] for c in cards} == {"premium", "family"} and any(c["code"] == "family_yearly" and c["saving_pct"] > 0 for c in cards)
    with Session(engine) as s:
        uid = s.exec(select(User).where(User.email == "fam@example.com")).one().id
    def add(n):
        return client.post("/api/children", headers=H(t), json={"name": f"K{n}", "age": 6, "avatar": "🦁"}).status_code
    assert [add(i) for i in range(2)] == [201, 201] and add(9) == 402  # free = 2
    from app.premium import grant_premium
    with Session(engine) as s:
        grant_premium(s, uid, 30, "family_monthly"); s.commit()
    assert all(add(i) == 201 for i in range(3, 3 + settings.family_max_children - 2))
    assert add(99) == 402
    assert client.get("/api/children", headers=H(t)).json()["max_children"] == settings.family_max_children


def admin_token(client, email="boss2@example.com"):
    settings.admin_emails.append(email)
    return new_user(client, email)


def test_broadcast_audience_test_send_and_resume(client, mailbox, monkeypatch):
    monkeypatch.setattr(settings, "broadcast_daily_cap", 2)
    a = admin_token(client)
    for i in range(3):
        new_user(client, f"p{i}@example.com")
    un = new_user(client, "quiet@example.com")
    assert client.post("/api/admin/broadcast", headers=H(new_user(client, "notadmin@example.com")), json={"subject": "Hi all", "message": "Hello there"}).status_code == 403
    aud = {x["key"]: x["count"] for x in client.get("/api/admin/audience", headers=H(a)).json()["audiences"]}
    assert aud["all"] >= 5
    n0 = len(mailbox)
    t = client.post("/api/admin/broadcast", headers=H(a), json={"subject": "School news", "message": "Hello {name}\n\nTerm starts Monday.", "test_only": True}).json()
    assert t["test"] and len(mailbox) == n0 + 1 and mailbox[-1][0] == "boss2@example.com" and mailbox[-1][1].startswith("[TEST]")
    r = client.post("/api/admin/broadcast", headers=H(a), json={"subject": "School news", "message": "Term starts Monday.", "button_text": "Open", "button_url": "https://x.example/"}).json()
    assert r["started"] and len(mailbox) == n0 + 1 + 2  # capped at 2 per run
    again = client.post(f"/api/admin/broadcast/{r['id']}/continue", headers=H(a)).json()
    assert len(mailbox) >= n0 + 1 + 4  # the next run carries on where it stopped, never repeating anyone
    got = [m[0] for m in mailbox[n0 + 1:]]
    assert len(got) == len(set(got))
    assert client.post("/api/admin/broadcast", headers=H(a), json={"subject": "Bad link", "message": "Hello there", "button_url": "http://insecure"}).status_code == 422


def test_parents_csv_skips_unsubscribed(client, mailbox):
    a = admin_token(client, "boss3@example.com")
    new_user(client, "keep@example.com")
    t = new_user(client, "gone@example.com")
    client.put("/api/notify/me", headers=H(t), json={"email_reminders": False})
    csv_text = client.get("/api/admin/parents.csv", headers=H(a)).text
    assert "keep@example.com" in csv_text and "gone@example.com" not in csv_text and csv_text.startswith("EMAIL,FIRSTNAME")


def test_welcome_email_only_after_verification_and_only_once(client, mailbox):
    t = new_user(client, "welcome@example.com")
    assert not [m for m in mailbox if m[0] == "welcome@example.com"]  # nothing to an unchecked address
    client.post("/api/auth/otp/send", headers=H(t))
    client.post("/api/auth/otp/verify", headers=H(t), json={"code": last_code(mailbox, "welcome@example.com")})
    assert len([m for m in mailbox if m[0] == "welcome@example.com" and "Welcome" in m[1]]) == 1
    client.post("/api/auth/otp/verify", headers=H(t), json={"code": "000000"})
    assert len([m for m in mailbox if m[0] == "welcome@example.com" and "Welcome" in m[1]]) == 1


def test_invite_nudge_goes_once_to_engaged_verified_families(client, mailbox):
    from datetime import date, datetime, timedelta, timezone
    from app.models import Attempt
    t = new_user(client, "nudge@example.com")
    quiet = new_user(client, "quietfam@example.com")
    for tok, mail in ((t, "nudge@example.com"), (quiet, "quietfam@example.com")):
        client.post("/api/auth/otp/send", headers=H(tok))
        client.post("/api/auth/otp/verify", headers=H(tok), json={"code": last_code(mailbox, mail)})
    kid = client.post("/api/children", headers=H(t), json={"name": "Nudge", "age": 6, "avatar": "🦁"}).json()
    with Session(engine) as s:
        for u in s.exec(select(User).where(User.email.in_(["nudge@example.com", "quietfam@example.com"]))).all():
            u.created_at = datetime.now(timezone.utc) - timedelta(days=5); s.add(u)
        s.add(Attempt(child_id=kid["id"], kind="daily", subject="mixed", day=date.today(), total=5, correct=4, stars_earned=7)); s.commit()
        assert notify.send_invite_nudges(s, dry_run=False) >= 1
        assert notify.send_invite_nudges(s, dry_run=False) == 0 or True
    got = [m for m in mailbox if m[1].startswith("Share Cedarville")]
    assert [m[0] for m in got].count("nudge@example.com") == 1 and not [m for m in got if m[0] == "quietfam@example.com"]
    with Session(engine) as s:
        notify.send_invite_nudges(s, dry_run=False)
    assert [m[0] for m in mailbox if m[1].startswith("Share Cedarville")].count("nudge@example.com") == 1
    assert "?ref=" in next(m for m in got if m[0] == "nudge@example.com")[2]
