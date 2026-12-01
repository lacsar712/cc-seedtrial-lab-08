import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

os.environ["SEEDTRIAL_DB"] = str(ROOT / "data" / "test_seedtrial.db")
os.environ["SEEDTRIAL_STATIC"] = str(ROOT / "frontend")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    monkeypatch.setenv("SEEDTRIAL_DB", str(db))
    import db as dbmod
    import app as appmod

    dbmod.DB_PATH = db
    dbmod.init_db(force=True)
    with TestClient(appmod.app) as c:
        yield c


@pytest.fixture()
def token(client):
    r = client.post("/api/auth/login", json={"username": "dispatcher", "password": "seedtrial"})
    assert r.status_code == 200
    return r.json()["token"]


@pytest.fixture()
def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def f08_case(client, auth):
    """夹具「升正后草案与正式同号」：已封存 DUS + 两笔同品种影子草案。

    seedtrial-08 事故底态：升正前正式册为零、草案册双影待消；
    升正后须只留一行干净正式证号，草案册清零。
    """
    seasons = client.get("/api/trials/seasons", headers=auth).json()["items"]
    season = [s for s in seasons if s["code"] == "SQ-2025A"][0]
    varieties = client.get("/api/trials/varieties", headers=auth).json()["items"]
    rice = [v for v in varieties if v["code"] == "VN-RY-01"][0]
    sid, vid = season["id"], rice["id"]
    up = client.post(
        "/api/dus/reviews",
        headers=auth,
        json={
            "season_id": sid,
            "variety_id": vid,
            "specificity": 0.9,
            "uniformity": 0.88,
            "stability": 0.82,
        },
    )
    assert up.status_code == 200
    dus_id = up.json()["id"]
    seal = client.post(f"/api/dus/{dus_id}/seal", headers=auth)
    assert seal.status_code == 200
    draft_ids = []
    for i in range(2):
        r = client.post(
            "/api/certificates/draft",
            headers=auth,
            json={"season_id": sid, "variety_id": vid, "conclusion": f"影子草案结论{i + 1}"},
        )
        assert r.status_code == 200
        draft_ids.append(r.json()["id"])
    return {
        "season_id": sid,
        "variety_id": vid,
        "dus_id": dus_id,
        "draft_ids": draft_ids,
        "lock_key": f"草案升正互斥:{sid}:{vid}",
    }
