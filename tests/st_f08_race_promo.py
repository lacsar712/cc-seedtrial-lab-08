"""seedtrial-08 · 争用失败测：两路抢「草案升正互斥」，缺持锁不得双成。

并发段另起：败方仅记升正锁争用痕，正式册位禁写。
真双请求并发压迫见仓库根目录 race_st_f08_dual.py（P6 压迫目标 > 110 轮）。
"""


def _variety_certs(client, auth, season_id, variety_id):
    items = client.get("/api/certificates", headers=auth, params={"season_id": season_id}).json()["items"]
    return [c for c in items if c["variety_id"] == variety_id]


def test_promote_without_mutex_lock_never_double_success(client, auth, f08_case):
    """两路缺持锁抢升正：不得双成；败方只留争用痕，正式册位禁写。"""
    body = {"season_id": f08_case["season_id"], "variety_id": f08_case["variety_id"]}
    r1 = client.post("/api/certificates/promote", headers=auth, json=body)
    r2 = client.post("/api/certificates/promote", headers=auth, json=body)
    assert not (r1.status_code == 200 and r2.status_code == 200), "缺持锁仍双成，须红"
    assert r1.status_code == 409 and r2.status_code == 409, "未持「草案升正互斥」锁须 409"
    certs = _variety_certs(client, auth, f08_case["season_id"], f08_case["variety_id"])
    formal = [c for c in certs if c["cert_kind"] == "formal"]
    drafts = [c for c in certs if c["cert_kind"] == "draft"]
    assert formal == [], f"败方写入正式册，禁写被破: {len(formal)} 行"
    assert len(drafts) == 2, f"未升正时草案册须保持原状，实测 {len(drafts)} 行"
    logs = client.get("/api/audit/logs", headers=auth, params={"action": "争用失败"}).json()["items"]
    assert any(f08_case["lock_key"] in a["target"] for a in logs), "缺升正锁争用痕"


def test_promote_single_winner_under_mutex(client, auth, f08_case):
    """持锁一路升正消影；锁释后未持锁一路仅记争用痕，正式册不再增行。"""
    key = f08_case["lock_key"]
    body = {"season_id": f08_case["season_id"], "variety_id": f08_case["variety_id"]}
    acq = client.post("/api/locks/acquire", headers=auth, json={"lock_key": key, "ttl_seconds": 300})
    assert acq.status_code == 200
    ok = client.post("/api/certificates/promote", headers=auth, json=body)
    assert ok.status_code == 200
    client.post("/api/locks/release", headers=auth, json={"lock_key": key})
    loser = client.post("/api/certificates/promote", headers=auth, json=body)
    assert loser.status_code == 409, "锁释后未持锁再升正须 409"
    certs = _variety_certs(client, auth, f08_case["season_id"], f08_case["variety_id"])
    formal = [c for c in certs if c["cert_kind"] == "formal"]
    drafts = [c for c in certs if c["cert_kind"] == "draft"]
    assert len(formal) == 1 and drafts == [], f"升正后须单行正式且草案清零: formal={len(formal)} draft={len(drafts)}"
    logs = client.get("/api/audit/logs", headers=auth, params={"action": "争用失败"}).json()["items"]
    assert any(key in a["target"] for a in logs), "败方须留升正锁争用痕"
