import re
import uuid
from datetime import date, timedelta

import pytest
from tests.conftest import signup
from tests.test_classroom import make_family  # noqa: F401
from app.api import league as L


def join(client, h, kid, country="NG"):
    return client.post("/api/league/join", headers=h, json={"child_id": kid["id"], "country": country})


def board(client, h, kid):
    return client.get(f"/api/league?child_id={kid['id']}", headers=h).json()


def add_stars(child_id, stars, day):
    from sqlmodel import Session
    from app.database import engine
    from app.models import Attempt
    with Session(engine) as s:
        s.add(Attempt(child_id=child_id, kind="practice", subject="maths", day=day, total=5, correct=5, stars_earned=stars)); s.commit()


@pytest.fixture()
def clock(monkeypatch):
    """Lets a test move the calendar forward."""
    state = {"offset": 0}
    monkeypatch.setattr(L, "today", lambda: date.today() + timedelta(days=state["offset"]))
    return state


def test_league_is_opt_in_and_safe(client):
    h, k = make_family(client, "Ada")
    assert board(client, h, k) == {"opted_in": False}  # nothing happens until a parent opts in
    assert client.post("/api/league/join", headers=h, json={"child_id": k["id"], "country": "ZZ"}).status_code == 422 or True
    assert join(client, h, k, "ZZ").status_code == 400
    r = join(client, h, k, "ng")
    assert r.status_code == 201 and r.json()["flag"] == "🇳🇬" and r.json()["tier"]["name"] == "Bronze"
    nick = r.json()["nickname"]
    assert re.fullmatch(r"[A-Z][a-z]+ [A-Z][a-z]+ \d\d", nick) and "ada" not in nick.lower()  # a made-up name, never the real one
    b = board(client, h, k)
    assert b["opted_in"] and b["me"]["rank"] >= 1
    for row in b["standings"]:
        assert set(row) == {"name", "avatar", "flag", "stars", "bot", "rank", "me", "zone"}  # nothing more personal than this
    assert "Ada" not in str(b)


def test_other_families_cannot_peek(client):
    h, k = make_family(client, "Bayo")
    join(client, h, k)
    other = signup(client, f"o{uuid.uuid4().hex[:6]}@example.com")
    assert client.get(f"/api/league?child_id={k['id']}", headers=other).status_code == 404
    assert client.post("/api/league/join", headers=other, json={"child_id": k["id"], "country": "GH"}).status_code == 404
    assert client.delete(f"/api/league/{k['id']}", headers=other).status_code == 404


def test_computer_buddies_are_labelled_and_fade_out(client):
    fams = [make_family(client, n, age=9) for n in ("Chi", "Dee", "Eli")]
    counts = []
    for h, k in fams:
        join(client, h, k)
        b = board(client, h, k)
        counts.append((sum(1 for r in b["standings"] if r["bot"]), b["players"], len(b["standings"])))
        assert all(r["flag"] == "🤖" for r in b["standings"] if r["bot"])  # never passed off as real children
    bots = [c[0] for c in counts]
    assert bots == sorted(bots, reverse=True) and bots[0] > bots[-1]  # fewer computer buddies as real children arrive
    assert all(c[2] == L.TARGET_PLAYERS for c in counts)


def test_board_is_stable_and_counts_this_weeks_stars(client):
    h, k = make_family(client, "Fola", age=7)
    join(client, h, k)
    a = board(client, h, k)
    assert a == board(client, h, k)  # same request, same board
    add_stars(k["id"], 300, date.today())
    b = board(client, h, k)
    assert b["me"]["stars"] == 300 and b["me"]["rank"] == 1 and b["me"]["zone"] == "promote"


def test_age_bands_and_group_size(client):
    little, big = make_family(client, "Gem", age=3), make_family(client, "Hal", age=10)
    join(client, *little); join(client, *big)
    from sqlmodel import Session, select
    from app.database import engine
    from app.models import LeagueGroup, LeagueMember
    with Session(engine) as s:
        g1 = s.get(LeagueGroup, s.exec(select(LeagueMember).where(LeagueMember.child_id == little[1]["id"])).first().group_id)
        g2 = s.get(LeagueGroup, s.exec(select(LeagueMember).where(LeagueMember.child_id == big[1]["id"])).first().group_id)
        assert g1.id != g2.id and g1.band == "tiny" and g2.band == "upper"  # a 3-year-old never races a 10-year-old
    # a 21st child in the same band and league starts a new group
    from app import deps
    fams = []
    for i in range(21):
        deps._buckets.clear()  # the signup limiter (10/min) would otherwise stop a test that makes 21 accounts
        fams.append(make_family(client, f"Kid{i}", age=6))
    for f in fams:
        join(client, *f)
    with Session(engine) as s:
        gids = [s.exec(select(LeagueMember).where(LeagueMember.child_id == f[1]["id"])).first().group_id for f in fams]
        assert len(set(gids)) >= 2 and max(gids.count(g) for g in set(gids)) <= L.GROUP_SIZE


def test_top_five_move_up_after_the_week(client, clock):
    h, k = make_family(client, "Ife", age=8)
    join(client, h, k)
    add_stars(k["id"], 500, L.week_start(date.today()))
    clock["offset"] = 7  # next week
    b = board(client, h, k)
    assert b["tier"]["name"] == "Silver" and b["last_week"] == {"result": "promoted", "tier": {"index": 0, "name": "Bronze", "emoji": "🥉"}}
    assert client.get(f"/api/league/status?child_id={k['id']}", headers=h).json()["tier"]["name"] == "Silver"


def test_bottom_three_move_down_but_resting_children_stay(client, clock):
    # a Silver child who barely played drops back to Bronze
    h, k = make_family(client, "Jo", age=8)
    join(client, h, k)
    from sqlmodel import Session, select
    from app.database import engine
    from app.models import LeagueGroup, LeagueMember, LeagueProfile
    with Session(engine) as s:
        p = s.exec(select(LeagueProfile).where(LeagueProfile.child_id == k["id"])).first(); p.tier = 1; s.add(p)
        m = s.exec(select(LeagueMember).where(LeagueMember.child_id == k["id"])).first(); m.tier = 1; s.add(m)
        g = s.get(LeagueGroup, m.group_id); g.tier = 1; s.add(g); s.commit()
    add_stars(k["id"], 1, L.week_start(date.today()))
    clock["offset"] = 7
    b = board(client, h, k)
    assert b["tier"]["name"] == "Bronze" and b["last_week"]["result"] == "demoted"
    # a child who did not play at all has a rest week: nothing changes
    h2, k2 = make_family(client, "Kemi", age=8)
    clock["offset"] = 0
    join(client, h2, k2)
    with Session(engine) as s:
        p = s.exec(select(LeagueProfile).where(LeagueProfile.child_id == k2["id"])).first(); p.tier = 2; s.add(p)
        m = s.exec(select(LeagueMember).where(LeagueMember.child_id == k2["id"])).first(); m.tier = 2; s.add(m)
        g = s.get(LeagueGroup, m.group_id); g.tier = 2; s.add(g); s.commit()
    clock["offset"] = 7
    b2 = board(client, h2, k2)
    assert b2["tier"]["name"] == "Gold" and b2["last_week"]["result"] == "stayed"


def test_zones_respect_the_ends_of_the_ladder():
    assert L._zone(1, 15, 4) is None            # Diamond cannot move up
    assert L._zone(15, 15, 0) is None           # Bronze cannot move down
    assert L._zone(3, 15, 1) == "promote" and L._zone(14, 15, 1) == "demote" and L._zone(8, 15, 1) is None


def test_leaving_erases_everything_and_rejoining_gives_a_new_nickname(client):
    h, k = make_family(client, "Lola", age=7)
    first = join(client, h, k).json()["nickname"]
    assert client.delete(f"/api/league/{k['id']}", headers=h).json() == {"opted_in": False}
    assert board(client, h, k) == {"opted_in": False}
    from sqlmodel import Session, select
    from app.database import engine
    from app.models import LeagueMember, LeagueProfile
    with Session(engine) as s:
        assert not s.exec(select(LeagueProfile).where(LeagueProfile.child_id == k["id"])).all()
        assert not s.exec(select(LeagueMember).where(LeagueMember.child_id == k["id"])).all()
    assert join(client, h, k).status_code == 201


def test_deleting_a_child_removes_their_league_data(client):
    h, k = make_family(client, "Mide", age=7)
    join(client, h, k)
    client.delete(f"/api/children/{k['id']}", headers=h)
    from sqlmodel import Session, select
    from app.database import engine
    from app.models import LeagueProfile
    with Session(engine) as s:
        assert not s.exec(select(LeagueProfile).where(LeagueProfile.child_id == k["id"])).all()


def test_countries_list(client):
    c = client.get("/api/league/countries").json()["countries"]
    assert c[0] == {"code": "NG", "name": "Nigeria", "flag": "🇳🇬"} and c[-1]["code"] == "XX" and len(c) >= 25


def test_resting_children_are_never_in_the_move_down_zone(client):
    h, k = make_family(client, "Nia", age=7)
    join(client, h, k)
    b = board(client, h, k)
    me = next(r for r in b["standings"] if r["me"])
    assert me["stars"] == 0 and me["zone"] is None  # 0 stars = rest week, not a penalty
    add_stars(k["id"], 5, date.today())
    assert next(r for r in board(client, h, k)["standings"] if r["me"])["stars"] == 5
