"""Weekly leagues, like Duolingo's, made safe for children.

  * A PARENT opts a child in. Nobody is ever added automatically.
  * Other children only ever see a made-up nickname ("Brave Zebra 42"), the child's buddy and a country flag.
    Never a real name, never a profile, never chat.
  * Each week children are grouped (same age band and league tier, up to 20). The top 5 move up a league, the
    bottom 3 move down, and a child who did not play that week simply stays where they are (a rest week).
  * Until enough real children have joined, groups are topped up with clearly labelled computer buddies (🤖)
    so a league is never empty. They fade out as real children arrive.
"""
from __future__ import annotations

import random
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, delete, select

from app.api.children import STARTER_AVATARS
from app.database import get_session
from app.deps import get_current_user, get_own_child
from app.models import Attempt, Child, LeagueGroup, LeagueMember, LeagueProfile, User

router = APIRouter(prefix="/league", tags=["league"])

TIERS = [("Bronze", "🥉"), ("Silver", "🥈"), ("Gold", "🥇"), ("Sapphire", "💎"), ("Diamond", "👑")]
GROUP_SIZE, TARGET_PLAYERS, PROMOTE_TOP, DEMOTE_BOTTOM = 20, 15, 5, 3
COUNTRIES = [("NG", "Nigeria"), ("GH", "Ghana"), ("KE", "Kenya"), ("ZA", "South Africa"), ("UG", "Uganda"), ("TZ", "Tanzania"),
             ("RW", "Rwanda"), ("SN", "Senegal"), ("CI", "Côte d'Ivoire"), ("CM", "Cameroon"), ("EG", "Egypt"), ("MA", "Morocco"),
             ("ET", "Ethiopia"), ("GB", "United Kingdom"), ("IE", "Ireland"), ("US", "United States"), ("CA", "Canada"),
             ("AU", "Australia"), ("NZ", "New Zealand"), ("IN", "India"), ("PK", "Pakistan"), ("AE", "United Arab Emirates"),
             ("SA", "Saudi Arabia"), ("SG", "Singapore"), ("MY", "Malaysia"), ("PH", "Philippines"), ("FR", "France"),
             ("DE", "Germany"), ("NL", "Netherlands"), ("BR", "Brazil"), ("XX", "Prefer not to say")]
CODES = {c for c, _ in COUNTRIES}
ADJ = ["Happy", "Brave", "Clever", "Sunny", "Gentle", "Speedy", "Jolly", "Bright", "Kind", "Lucky", "Cheeky", "Calm", "Super", "Merry"]
ANIMALS = ["Lion", "Panda", "Zebra", "Owl", "Dolphin", "Eagle", "Turtle", "Fox", "Koala", "Giraffe", "Rabbit", "Penguin", "Tiger", "Parrot"]


def today() -> date:  # a function so tests can move the calendar
    return date.today()


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def flag(code: str) -> str:
    return "🌍" if code == "XX" else chr(0x1F1E6 + ord(code[0]) - 65) + chr(0x1F1E6 + ord(code[1]) - 65)


def _nickname(rng: random.Random) -> str:
    return f"{rng.choice(ADJ)} {rng.choice(ANIMALS)} {rng.randint(10, 99)}"


# ----------------------------------------------------------------- standings
def _weekly_stars(session: Session, child_id: int, ws: date) -> int:
    return sum(a.stars_earned for a in session.exec(select(Attempt).where(
        Attempt.child_id == child_id, Attempt.day >= ws, Attempt.day < ws + timedelta(days=7))).all())


def _bot(group: LeagueGroup, i: int, frac: float) -> dict:
    rng = random.Random(f"bot:{group.id}:{i}")
    name, avatar = f"{rng.choice(ADJ)} {rng.choice(ANIMALS)}", rng.choice(STARTER_AVATARS)
    target = int([40, 70, 100, 140, 180][group.tier] * rng.uniform(0.2, 1.05) * rng.uniform(0.9, 1.1))
    return {"name": name, "avatar": avatar, "flag": "🤖", "stars": int(target * frac), "bot": True, "child_id": None}


def standings(session: Session, group: LeagueGroup, final: bool = False) -> list[dict]:
    ws = group.week_start
    frac = 1.0 if final or today() >= ws + timedelta(days=7) else min(1.0, ((today() - ws).days + 1) / 7)
    members = session.exec(select(LeagueMember).where(LeagueMember.group_id == group.id)).all()
    rows = []
    for m in members:
        prof = session.exec(select(LeagueProfile).where(LeagueProfile.child_id == m.child_id)).first()
        ch = session.get(Child, m.child_id)
        if prof is None or ch is None:
            continue
        rows.append({"name": prof.nickname, "avatar": ch.avatar, "flag": flag(prof.country), "stars": _weekly_stars(session, m.child_id, ws),
                     "bot": False, "child_id": m.child_id})
    rows += [_bot(group, i, frac) for i in range(max(0, TARGET_PLAYERS - len(rows)))]  # fewer computer buddies as real children join
    rows.sort(key=lambda r: (-r["stars"], r["bot"], r["name"]))
    rank, prev = 0, None
    for i, r in enumerate(rows, 1):
        if r["stars"] != prev:
            rank, prev = i, r["stars"]
        r["rank"] = rank
    return rows


def _zone(rank: int, n: int, tier: int) -> str | None:
    if tier < len(TIERS) - 1 and rank <= PROMOTE_TOP:
        return "promote"
    if tier > 0 and n > PROMOTE_TOP + DEMOTE_BOTTOM and rank > n - DEMOTE_BOTTOM:
        return "demote"
    return None


def _apply_zones(rows: list[dict], tier: int) -> None:
    """Moving up or down is decided only among children who actually played this week (and the computer buddies).
    A child with 0 stars is on a rest week: they never show in the red zone and they never shield anyone else."""
    n = sum(1 for r in rows if r["bot"] or r["stars"] > 0)
    for r in rows:
        r["zone"] = None if (not r["bot"] and r["stars"] == 0) else _zone(r["rank"], n, tier)


def _finalize(session: Session, member: LeagueMember, prof: LeagueProfile) -> None:
    """Once a week is over: decide promoted / demoted / stayed and move the child's league."""
    if member.result is not None:
        return
    group = session.get(LeagueGroup, member.group_id)
    result = "stayed"
    if group is not None:
        rows = standings(session, group, final=True)
        _apply_zones(rows, member.tier)
        me = next((r for r in rows if r["child_id"] == member.child_id), None)
        if me:  # a rest week (0 stars) has no zone, so nothing changes
            result = {"promote": "promoted", "demote": "demoted"}.get(me["zone"], "stayed")
    member.result = result
    prof.tier = max(0, min(len(TIERS) - 1, member.tier + {"promoted": 1, "demoted": -1}.get(result, 0)))
    session.add(member)
    session.add(prof)
    session.commit()


def _ensure_member(session: Session, prof: LeagueProfile, child: Child) -> LeagueMember:
    ws = week_start(today())
    cur = session.exec(select(LeagueMember).where(LeagueMember.child_id == child.id, LeagueMember.week_start == ws)).first()
    if cur:
        return cur
    for old in session.exec(select(LeagueMember).where(LeagueMember.child_id == child.id, LeagueMember.week_start < ws)).all():
        _finalize(session, old, prof)
    group = None
    for g in session.exec(select(LeagueGroup).where(LeagueGroup.week_start == ws, LeagueGroup.tier == prof.tier, LeagueGroup.band == child.level)).all():
        if len(session.exec(select(LeagueMember).where(LeagueMember.group_id == g.id)).all()) < GROUP_SIZE:
            group = g
            break
    if group is None:
        group = LeagueGroup(week_start=ws, tier=prof.tier, band=child.level)
        session.add(group)
        session.flush()
    m = LeagueMember(child_id=child.id, week_start=ws, group_id=group.id, tier=prof.tier)
    session.add(m)
    session.commit()
    session.refresh(m)
    return m


# ----------------------------------------------------------------- API
def _tier(i: int) -> dict:
    return {"index": i, "name": TIERS[i][0], "emoji": TIERS[i][1]}


@router.get("/countries")
def countries() -> dict:
    return {"countries": [{"code": c, "name": n, "flag": flag(c)} for c, n in COUNTRIES]}


def _profile(session: Session, child_id: int) -> LeagueProfile | None:
    return session.exec(select(LeagueProfile).where(LeagueProfile.child_id == child_id)).first()


@router.get("/status")
def status(child_id: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    child = get_own_child(child_id, user, session)
    p = _profile(session, child.id)
    if p is None:
        return {"opted_in": False}
    return {"opted_in": True, "nickname": p.nickname, "country": p.country, "flag": flag(p.country), "tier": _tier(p.tier)}


class JoinIn(BaseModel):
    child_id: int
    country: str = Field(default="XX", min_length=2, max_length=2)


@router.post("/join", status_code=201)
def join(body: JoinIn, user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    child = get_own_child(body.child_id, user, session)
    code = body.country.upper()
    if code not in CODES:
        raise HTTPException(400, "Please pick a country from the list.")
    p = _profile(session, child.id)
    if p is None:
        p = LeagueProfile(child_id=child.id, nickname=_nickname(random.Random()), country=code)
    else:
        p.country = code
    session.add(p)
    session.commit()
    _ensure_member(session, p, child)
    return status(child.id, user, session)


@router.delete("/{child_id}")
def leave(child_id: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    """Takes the child out and erases their league data."""
    child = get_own_child(child_id, user, session)
    session.exec(delete(LeagueMember).where(LeagueMember.child_id == child.id))
    session.exec(delete(LeagueProfile).where(LeagueProfile.child_id == child.id))
    session.commit()
    return {"opted_in": False}


@router.get("")
def my_league(child_id: int, user: User = Depends(get_current_user), session: Session = Depends(get_session)) -> dict:
    child = get_own_child(child_id, user, session)
    p = _profile(session, child.id)
    if p is None:
        return {"opted_in": False}
    m = _ensure_member(session, p, child)
    session.refresh(p)
    group = session.get(LeagueGroup, m.group_id)
    rows = standings(session, group)
    _apply_zones(rows, group.tier)
    for r in rows:
        r["me"] = r["child_id"] == child.id
        r.pop("child_id")
    me = next((r for r in rows if r["me"]), None)
    last = session.exec(select(LeagueMember).where(LeagueMember.child_id == child.id, LeagueMember.week_start == m.week_start - timedelta(days=7))).first()
    ends = m.week_start + timedelta(days=6)
    return {
        "opted_in": True, "nickname": p.nickname, "flag": flag(p.country), "tier": _tier(group.tier), "tiers": [_tier(i) for i in range(len(TIERS))],
        "week_ends": ends.isoformat(), "days_left": max(0, (ends - today()).days), "players": sum(1 for r in rows if not r["bot"]),
        "standings": rows, "me": {"rank": me["rank"], "stars": me["stars"], "zone": me["zone"]} if me else None,
        "promote_top": PROMOTE_TOP, "demote_bottom": DEMOTE_BOTTOM,
        "last_week": {"result": last.result, "tier": _tier(last.tier)} if last and last.result else None,
    }
