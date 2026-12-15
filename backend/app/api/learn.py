"""Quizzes and videos for children."""
from __future__ import annotations

import random
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app import gamify
from app.config import settings
from app.database import get_session
from app.deps import get_current_user, get_own_child, is_premium
from app.models import AssignmentResult, Attempt, Child, MissedQuestion, Question, User, Video, utcnow

router = APIRouter(prefix="/learn", tags=["learn"])

DAILY_COUNT = 5
SUBJECT_EMOJI = {
    "letters": "🔤", "numbers": "🔢", "maths": "➕", "colours": "🎨", "shapes": "🔷", "animals": "🐾",
    "nature": "🌳", "body": "🖐️", "english": "📖", "science": "🔬", "nigeria": "🇳🇬", "world": "🌍",
    "food": "🍎", "vehicles": "🚌", "feelings": "😊", "clothes": "👕", "home": "🏠", "manners": "🙏", "opposites": "↔️",
    "rhymes": "🎵", "time": "⏰", "weather": "🌦️", "senses": "👃", "health": "💪", "community": "👩‍⚕️", "transport": "🚆",
    "patterns": "🔁", "safety": "🚦", "plants": "🌱", "money": "💵", "computers": "💻",
}
SUBJECT_LABEL = {"maths": "Maths", "nigeria": "Nigeria", "world": "Our World", "vehicles": "Vehicles", "community": "Helpers", "senses": "Senses", "computers": "Computers"}


def _pool(session: Session, level: str, subject: str | None = None) -> list[Question]:
    stmt = select(Question).where(Question.level == level, Question.approved == True, Question.owner_id == None)  # noqa: E711,E712
    if subject:
        stmt = stmt.where(Question.subject == subject)
    return list(session.exec(stmt.order_by(Question.id)).all())


def _public(q: Question, rng: random.Random) -> dict:
    opts = list(q.options)
    rng.shuffle(opts)
    return {"id": q.id, "subject": q.subject, "visual": q.visual, "prompt": q.prompt, "options": opts}


def _daily_questions(session: Session, child: Child, day: date) -> list[Question]:
    pool = _pool(session, child.level)
    rng = random.Random(f"{child.id}:{day.isoformat()}")
    return rng.sample(pool, min(DAILY_COUNT, len(pool)))


def _practice_used_today(session: Session, child: Child) -> int:
    return len(session.exec(select(Attempt).where(
        Attempt.child_id == child.id, Attempt.kind == "practice", Attempt.day == date.today())).all())


def _daily_attempt(session: Session, child: Child, day: date) -> Attempt | None:
    return session.exec(select(Attempt).where(
        Attempt.child_id == child.id, Attempt.kind == "daily", Attempt.day == day)).first()


@router.get("/daily")
def daily(child_id: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    child = get_own_child(child_id, user, session)
    today = date.today()
    done = _daily_attempt(session, child, today)
    qs = _daily_questions(session, child, today)
    rng = random.Random(f"shuffle:{child.id}:{today.isoformat()}")
    done_days = {a.day for a in session.exec(select(Attempt).where(
        Attempt.child_id == child.id, Attempt.kind == "daily", Attempt.day >= today - timedelta(days=6))).all()}
    week = [{"day": (today - timedelta(days=6 - i)).isoformat(), "done": (today - timedelta(days=6 - i)) in done_days}
            for i in range(7)]
    return {
        "date": today.isoformat(),
        "week": week,
        "already_done": done is not None,
        "result": {"correct": done.correct, "total": done.total, "stars": done.stars_earned} if done else None,
        "questions": [_public(q, rng) for q in qs],
    }


@router.get("/subjects")
def subjects(child_id: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    child = get_own_child(child_id, user, session)
    counts: dict[str, int] = {}
    for q in _pool(session, child.level):
        counts[q.subject] = counts.get(q.subject, 0) + 1
    premium = is_premium(session, user.id)
    used = _practice_used_today(session, child)
    return {
        "subjects": [
            {"key": k, "label": SUBJECT_LABEL.get(k, k.capitalize()), "emoji": SUBJECT_EMOJI.get(k, "⭐"), "count": n,
             "locked": (not premium) and k not in settings.free_subjects}
            for k, n in sorted(counts.items(), key=lambda kv: (kv[0] not in settings.free_subjects, kv[0]))
        ],
        "premium": premium,
        "practice_left": None if premium else max(0, settings.free_practice_per_day - used),
    }


@router.get("/practice")
def practice(child_id: int, subject: str | None = None, count: int = Query(5, ge=3, le=10),
             user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    child = get_own_child(child_id, user, session)
    premium = is_premium(session, user.id)
    if not premium and _practice_used_today(session, child) >= settings.free_practice_per_day:
        raise HTTPException(402, "You've finished today's free practice! Come back tomorrow, or ask a grown-up about Premium.")
    if not premium and gamify.settle_hearts(child) <= 0:
        session.add(child); session.commit()
        raise HTTPException(409, "You are out of hearts! 💔 They come back by themselves, or practise your weak spots to win one back.")
    if subject and not premium and subject not in settings.free_subjects:
        raise HTTPException(402, "This subject is part of Premium. Ask a grown-up to unlock every subject!")
    pool = _pool(session, child.level, subject)
    if not subject and not premium:  # "Surprise Me" for free families draws from the free subjects only
        pool = [q for q in pool if q.subject in settings.free_subjects] or pool
    if not pool:
        raise HTTPException(404, "No questions here yet.")
    if not premium:
        count = min(count, 5)
    rng = random.Random()
    picked = rng.sample(pool, min(count, len(pool)))
    return {"subject": subject or "mixed", "questions": [_public(q, rng) for q in picked]}


class AnswerIn(BaseModel):
    question_id: int
    answer: str = Field(max_length=200)


class CheckIn(BaseModel):
    child_id: int
    question_id: int
    answer: str = Field(max_length=200)
    assignment_id: int | None = None


@router.post("/check")
def check(body: CheckIn, user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    """Instant feedback after each tap. Records nothing; scoring happens in /submit."""
    child = get_own_child(body.child_id, user, session)
    q = session.get(Question, body.question_id)
    if body.assignment_id is not None:
        from app.api.classroom import assignment_for_child  # lazy: avoids a circular import
        a = assignment_for_child(session, child, body.assignment_id)
        if q is None or q.id not in a.question_ids:
            raise HTTPException(404, "Unknown question.")
    elif q is None or q.level != child.level or not q.approved or q.owner_id is not None:
        raise HTTPException(404, "Unknown question.")
    return {"correct": body.answer.strip() == q.answer, "answer": q.answer, "explanation": q.explanation}


class SubmitIn(BaseModel):
    child_id: int
    kind: str = Field(pattern="^(daily|practice|weak|assignment)$")
    subject: str = "mixed"
    assignment_id: int | None = None
    answers: list[AnswerIn] = Field(min_length=1, max_length=30)


@router.post("/submit")
def submit(body: SubmitIn, user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    child = get_own_child(body.child_id, user, session)
    today = date.today()
    ids = [a.question_id for a in body.answers]
    if len(set(ids)) != len(ids):
        raise HTTPException(400, "Duplicate questions.")

    assignment = None
    if body.kind == "assignment":
        from app.api.classroom import assignment_for_child
        if body.assignment_id is None:
            raise HTTPException(400, "Missing assignment.")
        assignment = assignment_for_child(session, child, body.assignment_id)
        if session.exec(select(AssignmentResult).where(AssignmentResult.assignment_id == assignment.id,
                                                       AssignmentResult.child_id == child.id)).first():
            raise HTTPException(409, "This homework is already handed in. Well done!")
        if set(ids) != set(assignment.question_ids):
            raise HTTPException(400, "These are not the homework questions.")
    elif len(ids) > 10:
        raise HTTPException(400, "Too many questions.")
    elif body.kind == "daily":
        if _daily_attempt(session, child, today):
            raise HTTPException(409, "Today's quiz is already done. Come back tomorrow!")
        expected = {q.id for q in _daily_questions(session, child, today)}
        if set(ids) != expected:
            raise HTTPException(400, "These are not today's questions.")
    elif body.kind == "practice":  # weak-spot practice is always free
        if not is_premium(session, user.id) and _practice_used_today(session, child) >= settings.free_practice_per_day:
            raise HTTPException(402, "Free practice for today is finished.")

    questions = {q.id: q for q in session.exec(select(Question).where(Question.id.in_(ids))).all()}
    if len(questions) != len(ids) or (assignment is None and any(q.level != child.level or q.owner_id is not None for q in questions.values())):
        raise HTTPException(400, "Unknown question.")

    review, correct = [], 0
    for a in body.answers:
        q = questions[a.question_id]
        ok = a.answer.strip() == q.answer
        correct += ok
        review.append({"question_id": q.id, "correct": ok, "answer": q.answer, "explanation": q.explanation})

    total = len(body.answers)
    stars = correct + (2 if correct == total else 0) + (3 if body.kind == "daily" else 0)
    gems = correct + (2 if correct == total else 0) + (5 if body.kind == "daily" else 0)
    _record_misses(session, child, questions, review)
    session.add(Attempt(child_id=child.id, kind=body.kind, subject="homework" if assignment else ("mixed" if body.kind == "weak" else body.subject), day=today,
                        total=total, correct=correct, stars_earned=stars))
    if assignment:
        session.add(AssignmentResult(assignment_id=assignment.id, child_id=child.id, correct=correct, total=total, stars=stars,
                                     answers=[{"question_id": r["question_id"], "correct": r["correct"]} for r in review],
                                     late=bool(assignment.due_date and today > assignment.due_date)))
    child.stars += stars
    child.gems = (child.gems or 0) + gems
    premium = is_premium(session, user.id)
    hearts_lost, heart_won, freeze_used = 0, False, False
    if body.kind == "practice" and not premium:
        hearts_lost = gamify.lose_hearts(child, total - correct)  # only free practice costs hearts, and the round is never cut short
    elif body.kind == "weak" and correct >= 3 and not premium:
        gamify.add_hearts(child, 1)
        heart_won = True
    if body.kind == "daily":
        if child.last_daily == today - timedelta(days=1):
            child.streak += 1
        elif child.last_daily == today - timedelta(days=2) and (child.freezes or 0) > 0 and child.streak > 0:
            child.freezes = (child.freezes or 0) - 1  # a streak freeze quietly covers ONE missed day
            child.streak += 1
            freeze_used = True
        else:
            child.streak = 1
        child.best_streak = max(child.best_streak, child.streak)
        child.last_daily = today
    session.add(child)
    session.commit()
    return {"correct": correct, "total": total, "stars_earned": stars, "stars": child.stars,
            "streak": child.streak, "review": review, "gems_earned": gems, "hearts_lost": hearts_lost,
            "heart_won": heart_won, "freeze_used": freeze_used, **gamify.game_state(child, premium)}


@router.get("/videos")
def videos(child_id: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    child = get_own_child(child_id, user, session)
    if not settings.enable_videos:  # switched off until videos are owned or licensed
        return {"videos": [], "enabled": False}
    premium = is_premium(session, user.id)
    out = []
    for v in session.exec(select(Video).where(Video.active == True).order_by(Video.id)).all():  # noqa: E712
        if v.levels and child.level not in v.levels:
            continue
        locked = v.premium and not premium
        out.append({"id": v.id, "title": v.title, "category": v.category, "emoji": v.emoji,
                    "premium": v.premium, "locked": locked,
                    "youtube_id": None if locked else v.youtube_id})
    return {"videos": out, "enabled": True}


# ----------------------------------------------------------------- weak spots, hearts, gems
def _record_misses(session: Session, child: Child, questions: dict, review: list[dict]) -> None:
    """Remember what was got wrong (until it is got right), so 'Practise my weak spots' can bring it back."""
    ids = [r["question_id"] for r in review]
    rows = {m.question_id: m for m in session.exec(select(MissedQuestion).where(
        MissedQuestion.child_id == child.id, MissedQuestion.question_id.in_(ids))).all()}
    for r in review:
        q, row = questions[r["question_id"]], rows.get(r["question_id"])
        if r["correct"]:
            if row:
                session.delete(row)
        elif q.owner_id is None and q.level == child.level:
            if row:
                row.misses += 1
                row.last_missed = utcnow()
                session.add(row)
            else:
                session.add(MissedQuestion(child_id=child.id, question_id=q.id))


def _weak_subjects(session: Session, child: Child) -> list[dict]:
    by: dict[str, list[int]] = {}
    for a in session.exec(select(Attempt).where(Attempt.child_id == child.id)).all():
        if a.subject in ("mixed", "homework"):
            continue
        t = by.setdefault(a.subject, [0, 0])
        t[0] += a.correct
        t[1] += a.total
    out = [{"key": k, "label": SUBJECT_LABEL.get(k, k.capitalize()), "emoji": SUBJECT_EMOJI.get(k, "⭐"), "pct": round(100 * c / t)}
           for k, (c, t) in by.items() if t >= 4 and c / t < 0.7]
    return sorted(out, key=lambda x: x["pct"])[:3]


def _missed_questions(session: Session, child: Child) -> list[Question]:
    rows = session.exec(select(MissedQuestion).where(MissedQuestion.child_id == child.id)
                        .order_by(MissedQuestion.misses.desc(), MissedQuestion.last_missed.desc())).all()
    out = []
    for m in rows:
        q = session.get(Question, m.question_id)
        if q and q.approved and q.owner_id is None and q.level == child.level:
            out.append(q)
    return out


@router.get("/status")
def status(child_id: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    """Hearts, gems, freezes and whether there is anything to practise: one cheap call for the Home screen."""
    child = get_own_child(child_id, user, session)
    state = gamify.game_state(child, is_premium(session, user.id))
    session.add(child)
    session.commit()  # settling refilled hearts is saved
    weak = _weak_subjects(session, child)
    return {**state, "weak_count": len(_missed_questions(session, child)), "weak_subjects": weak}


@router.get("/weak")
def weak(child_id: int, count: int = Query(5, ge=3, le=8), user: User = Depends(get_current_user),
         session: Session = Depends(get_session)) -> dict:
    """Practise my weak spots: first the exact questions they missed, then more from the subjects they find hardest.
    Always free, never costs a heart."""
    child = get_own_child(child_id, user, session)
    picked = _missed_questions(session, child)[:count]
    if len(picked) < count:
        have = {q.id for q in picked}
        rng = random.Random()
        for w in _weak_subjects(session, child):
            extra = [q for q in _pool(session, child.level, w["key"]) if q.id not in have]
            rng.shuffle(extra)
            for q in extra[: count - len(picked)]:
                picked.append(q); have.add(q.id)
            if len(picked) >= count:
                break
    if not picked:
        raise HTTPException(404, "No weak spots yet! Play a few quizzes first, and we will find what to practise. 🌟")
    rng = random.Random()
    return {"subject": "weak", "questions": [_public(q, rng) for q in picked]}


class ChildRef(BaseModel):
    child_id: int


@router.post("/refill-hearts")
def refill_hearts(body: ChildRef, user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    child = get_own_child(body.child_id, user, session)
    if gamify.settle_hearts(child) >= gamify.MAX_HEARTS:
        raise HTTPException(400, "Your hearts are already full! ❤️")
    if (child.gems or 0) < gamify.REFILL_COST:
        raise HTTPException(400, f"You need {gamify.REFILL_COST} 💎 for this. Finish quizzes to win gems!")
    child.gems = (child.gems or 0) - gamify.REFILL_COST
    gamify.add_hearts(child, gamify.MAX_HEARTS)
    session.add(child)
    session.commit()
    return gamify.game_state(child, is_premium(session, user.id))


@router.post("/buy-freeze")
def buy_freeze(body: ChildRef, user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    child = get_own_child(body.child_id, user, session)
    if (child.freezes or 0) >= gamify.MAX_FREEZES:
        raise HTTPException(400, f"You already have {gamify.MAX_FREEZES} streak freezes. 🧊")
    if (child.gems or 0) < gamify.FREEZE_COST:
        raise HTTPException(400, f"You need {gamify.FREEZE_COST} 💎 for a streak freeze. Keep playing to win gems!")
    child.gems = (child.gems or 0) - gamify.FREEZE_COST
    child.freezes = (child.freezes or 0) + 1
    session.add(child)
    session.commit()
    return gamify.game_state(child, is_premium(session, user.id))
