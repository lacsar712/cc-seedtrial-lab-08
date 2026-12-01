"""seedtrial-08 · 失败测乙：审定证书页不得把草案双影映成已升正假绿。

假绿分属不同服务，禁止单点救齐三红：
- 证书册投影（certificate_svc 列表）须把双影行标 shadow_suspect，页面不得给假绿；
- 审计服务（audit_svc）须立消影闸联查影子与正式，给出 cleared 凭据与草案消影留痕。
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db as dbmod  # noqa: E402
from db import now_iso  # noqa: E402

SHADOW_CERT_NO = re.compile(r"-P\d+$")


def _variety_certs(client, auth, season_id, variety_id):
    items = client.get("/api/certificates", headers=auth, params={"season_id": season_id}).json()["items"]
    return [c for c in items if c["variety_id"] == variety_id]


def _promote_with_lock(client, auth, case):
    key = case["lock_key"]
    acq = client.post("/api/locks/acquire", headers=auth, json={"lock_key": key, "ttl_seconds": 300})
    assert acq.status_code == 200
    try:
        return client.post(
            "/api/certificates/promote",
            headers=auth,
            json={"season_id": case["season_id"], "variety_id": case["variety_id"]},
        )
    finally:
        client.post("/api/locks/release", headers=auth, json={"lock_key": key})


def test_cert_page_single_true_green_after_promote(client, auth, f08_case):
    """升正后证书页数据：一行真绿正式，无疑影行、无 -P 影子证号。"""
    r = _promote_with_lock(client, auth, f08_case)
    assert r.status_code == 200
    items = _variety_certs(client, auth, f08_case["season_id"], f08_case["variety_id"])
    formal = [c for c in items if c["cert_kind"] == "formal"]
    assert len(formal) == 1, f"证书页应只映一行真绿正式，实测 {len(formal)} 行假绿"
    for c in items:
        assert c["shadow_suspect"] is False, f"双影行被映成已升正假绿: {c['cert_no']!r}"
        assert not SHADOW_CERT_NO.search(c["cert_no"] or ""), f"影子证号未消: {c['cert_no']!r}"


def test_cert_page_flags_legacy_dual_shadow(client, auth, f08_case):
    """历史脏影（直注入库）须被证书页数据标疑影，不得映成假绿；消影闸须报未消。"""
    r = _promote_with_lock(client, auth, f08_case)
    assert r.status_code == 200
    sid, vid = f08_case["season_id"], f08_case["variety_id"]
    with dbmod.connect() as conn:
        conn.execute(
            """INSERT INTO certificates(season_id,variety_id,dus_id,cert_no,cert_kind,conclusion,created_at,created_by)
               VALUES (?,?,?,?,?,?,?,?)""",
            (sid, vid, f08_case["dus_id"], "CERT-1-0001-P9", "formal", "事故遗留同号影", now_iso(), "legacy"),
        )
        conn.execute(
            """INSERT INTO certificates(season_id,variety_id,dus_id,cert_no,cert_kind,conclusion,created_at,created_by)
               VALUES (?,?,?,?,?,?,?,?)""",
            (sid, vid, None, None, "draft", "事故残留草案影", now_iso(), "legacy"),
        )
        conn.commit()
    items = _variety_certs(client, auth, sid, vid)
    suspects = [c for c in items if c.get("shadow_suspect")]
    assert suspects, "证书页未标疑影，草案双影被映成已升正假绿"
    assert any(c["cert_kind"] == "formal" for c in suspects), "同号正式双影须标疑影"
    assert any(c["cert_kind"] == "draft" for c in suspects), "残留草案影须标疑影"
    gate = client.get("/api/audit/cert_shadows", headers=auth, params={"season_id": sid})
    assert gate.status_code == 200
    row = [x for x in gate.json()["items"] if x["variety_id"] == vid][0]
    assert row["cleared"] is False, f"消影闸误报已消: {row}"
    assert row["formal_n"] >= 2 and row["draft_n"] >= 1


def test_audit_gate_records_purge_trace(client, auth, f08_case):
    """消影闸（审计服务）：升正后须给出已消影凭据与草案消影留痕。"""
    r = _promote_with_lock(client, auth, f08_case)
    assert r.status_code == 200
    gate = client.get("/api/audit/cert_shadows", headers=auth, params={"season_id": f08_case["season_id"]})
    assert gate.status_code == 200
    row = [x for x in gate.json()["items"] if x["variety_id"] == f08_case["variety_id"]][0]
    assert row["formal_n"] == 1 and row["draft_n"] == 0, f"消影闸仍见双影: {row}"
    assert row["cleared"] is True
    assert row["purge_traces"] >= 1, "缺草案消影留痕"
    logs = client.get("/api/audit/logs", headers=auth, params={"action": "草案消影"}).json()["items"]
    assert logs, "操作审计页查不到草案消影动作"
