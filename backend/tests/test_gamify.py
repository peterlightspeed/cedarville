from datetime import date, datetime, timedelta, timezone

from sqlmodel import Session, select

from app import gamify
from app.database import engine
from app.models import Child, MissedQuestion, Question, User
from tests.conftest import signup


def make_child(client, email, age=5):
    h = signup(client, email, "Parent")
    c = client.post("/api/children", headers=h, json={"name": "Kemi", "age": age, "avatar": "🦁"}).json()
    return h, c


def answer_all(client, h, kid, kind, questions, wrong=()):
    answers = []
    for i, q in enumerate(questions):
        chk = client.post("/api/learn/check", headers=h, json={"child_id": kid["id"], "question_id": q["id"], "answer": q["options"][0]}).json()
        right = chk["answer"]
        pick = next(o for o in q["options"] if o != right) if i in wrong else right
        answers.append({"question_id": q["id"], "answer": pick})
    return client.post("/api/learn/submit", headers=h, json={"child_id": kid["id"], "kind": kind, "subject": "maths", "answers": answers})


def test_hearts_refill_over_time_and_never_below_zero():
    c = Child(parent_id=1, name="A", age=5)
    now = datetime.now(timezone.utc)
    assert gamify.settle_hearts(c, now) == 5
    assert gamify.lose_hearts(c, 9, now) == 5 and c.hearts == 0
    assert gamify.settle_hearts(c, now + timedelta(minutes=gamify.HEART_MINUTES * 2 + 1)) == 2
    assert gamify.settle_hearts(c, now + timedelta(hours=3)) == 5 and c.hearts_at is None


def test_practice_costs_hearts_weak_spots_are_free_and_win_one_back(client):
    h, kid = make_child(client, "hearts@example.com")
    qs = client.get(f"/api/learn/practice?child_id={kid['id']}&count=5", headers=h).json()["questions"]
    r = answer_all(client, h, kid, "practice", qs, wrong=(0, 1)).json()
    assert r["hearts_lost"] == 2 and r["hearts"] == 3 and r["gems_earned"] == 3
    st = client.get(f"/api/learn/status?child_id={kid['id']}", headers=h).json()
    assert st["hearts"] == 3 and st["weak_count"] == 2 and st["next_heart_in"] is not None
    weak = client.get(f"/api/learn/weak?child_id={kid['id']}", headers=h).json()["questions"]
    assert len(weak) >= 2
    r2 = answer_all(client, h, kid, "weak", weak).json()  # all right: weak-spot practice never costs hearts
    assert r2["hearts_lost"] == 0 and r2["heart_won"] is True and r2["hearts"] == 4
    assert client.get(f"/api/learn/status?child_id={kid['id']}", headers=h).json()["weak_count"] == 0  # mastered ones leave the list


def test_out_of_hearts_blocks_free_practice_until_refill(client):
    h, kid = make_child(client, "empty@example.com")
    with Session(engine) as s:
        c = s.get(Child, kid["id"]); c.hearts, c.hearts_at, c.gems = 0, datetime.now(timezone.utc), 12; s.add(c); s.commit()
    assert client.get(f"/api/learn/practice?child_id={kid['id']}", headers=h).status_code == 409
    assert client.post("/api/learn/refill-hearts", headers=h, json={"child_id": kid["id"]}).json()["hearts"] == 5
    assert client.get(f"/api/learn/status?child_id={kid['id']}", headers=h).json()["gems"] == 2
    assert client.post("/api/learn/refill-hearts", headers=h, json={"child_id": kid["id"]}).status_code == 400  # already full
    assert client.get(f"/api/learn/practice?child_id={kid['id']}", headers=h).status_code == 200


def test_streak_freeze_covers_one_missed_day(client):
    h, kid = make_child(client, "freeze@example.com")
    with Session(engine) as s:
        c = s.get(Child, kid["id"]); c.streak, c.best_streak, c.freezes = 4, 4, 1
        c.last_daily = date.today() - timedelta(days=2); s.add(c); s.commit()
    d = client.get(f"/api/learn/daily?child_id={kid['id']}", headers=h).json()
    r = answer_all(client, h, kid, "daily", d["questions"]).json()
    assert r["streak"] == 5 and r["freeze_used"] is True and r["freezes"] == 0


def test_buying_a_freeze_needs_gems(client):
    h, kid = make_child(client, "shop@example.com")
    assert client.post("/api/learn/buy-freeze", headers=h, json={"child_id": kid["id"]}).status_code == 400
    with Session(engine) as s:
        c = s.get(Child, kid["id"]); c.gems = 25; s.add(c); s.commit()
    r = client.post("/api/learn/buy-freeze", headers=h, json={"child_id": kid["id"]}).json()
    assert r["freezes"] == 1 and r["gems"] == 5
