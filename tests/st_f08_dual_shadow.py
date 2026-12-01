"""seedtrial-08 · 失败测甲：升正须消草案双影（审定证书服务·升正闸）。

夹具「升正后草案与正式同号」复现事故：两笔影子草案升正后，
正式册残留同号双影（CERT-x-0001-P1 / -P2），且旁门可再写正式册。
钉死甲路径（升正同事务删草案、只留一行正式，失败则正式册无脏影）后本文件须全绿。
"""
import re

CLEAN_CERT_NO = re.compile(r"^CERT-\d+-\d{4}$")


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


def test_promote_leaves_single_formal_and_zero_draft(client, auth, f08_case):
    """升正同事务消影：只留一行正式、草案清零、证号为干净主号无同号。"""
    r = _promote_with_lock(client, auth, f08_case)
    assert r.status_code == 200
    certs = _variety_certs(client, auth, f08_case["season_id"], f08_case["variety_id"])
    formal = [c for c in certs if c["cert_kind"] == "formal"]
    drafts = [c for c in certs if c["cert_kind"] == "draft"]
    assert drafts == [], f"升正后草案册仍残留 {len(drafts)} 行双影"
    assert len(formal) == 1, f"升正后正式册应只留一行，实测 {len(formal)} 行同号双影"
    assert CLEAN_CERT_NO.match(formal[0]["cert_no"] or ""), (
        f"正式证号须为干净主号，禁带 -P 影子后缀，实测 {formal[0]['cert_no']!r}"
    )


def test_cert_ledger_clean_after_promote(client, auth, f08_case):
    """账实对照（证书册联查影子与正式）：升正后无双影嫌疑。"""
    r = _promote_with_lock(client, auth, f08_case)
    assert r.status_code == 200
    ledger = client.get(f"/api/reports/season/{f08_case['season_id']}/cert_ledger", headers=auth).json()
    mine = [x for x in ledger["items"] if x["variety_code"] == "VN-RY-01"][0]
    assert mine["formal_n"] == 1 and mine["draft_n"] == 0, f"账实对照仍见双影: {mine}"
    assert ledger["dual_shadow_suspects"] == [], f"双影嫌疑未清: {ledger['dual_shadow_suspects']}"


def test_side_doors_shut_after_promote(client, auth, f08_case):
    """升正班禁旁门：升正后再发证、再落草案、重复升正均须拒，正式册不增行。"""
    r = _promote_with_lock(client, auth, f08_case)
    assert r.status_code == 200
    body = {"season_id": f08_case["season_id"], "variety_id": f08_case["variety_id"]}
    again = client.post("/api/certificates/post_formal", headers=auth,
                        json={**body, "conclusion": "旁门复审通过"})
    assert again.status_code == 409, "升正后旁门正式发证须拒"
    re_draft = client.post("/api/certificates/draft", headers=auth,
                           json={**body, "conclusion": "旁门重建草案"})
    assert re_draft.status_code == 409, "升正后旁门再落草案须拒"
    twice = _promote_with_lock(client, auth, f08_case)
    assert twice.status_code in (404, 409), "重复升正须拒"
    certs = _variety_certs(client, auth, f08_case["season_id"], f08_case["variety_id"])
    formal = [c for c in certs if c["cert_kind"] == "formal"]
    assert len(formal) == 1, f"旁门未锁死，正式册增至 {len(formal)} 行"
