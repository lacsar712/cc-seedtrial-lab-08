"""seedtrial-08 · 并发双请求脚本：两路抢「草案升正互斥」。

每轮重置证书册 → 落两笔影子草案 → 两用户（dispatcher / dispatcher2）屏障对齐后
并发 acquire → promote → release。校验每轮：
  - 恰好一路升正 200（禁双成）；
  - 正式册恰一行且为干净主号（无 -P 影子后缀），草案册清零；
  - 败方仅留升正锁争用痕，正式册位禁写。
P6 压迫目标 > 110 轮（默认 120 轮），跑完汇总争用痕须不少于轮数。

跑法: .venv/bin/python race_st_f08_dual.py [--rounds 120]
"""
from __future__ import annotations

import argparse
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

CLEAN_CERT_NO = re.compile(r"^CERT-\d+-\d{4}$")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _bootstrap_db(db_path: Path) -> None:
    os.environ["SEEDTRIAL_DB"] = str(db_path)
    import db as dbmod

    dbmod.DB_PATH = db_path
    dbmod.init_db(force=True)
    with dbmod.connect() as conn:
        conn.execute(
            "INSERT INTO users(username,password_hash,display_name,role) VALUES (?,?,?,?)",
            ("dispatcher2", dbmod.sha_password("seedtrial"), "审定调度员乙", "dispatcher"),
        )
        conn.commit()


def _wait_health(base: str, timeout: float = 30.0) -> None:
    import httpx

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = httpx.get(f"{base}/api/health", timeout=2.0)
            if r.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.3)
    raise RuntimeError("服务未就绪")


def _login(base: str, username: str) -> "object":
    import httpx

    c = httpx.Client(base_url=base, timeout=10.0)
    r = c.post("/api/auth/login", json={"username": username, "password": "seedtrial"})
    r.raise_for_status()
    c.headers["Authorization"] = f"Bearer {r.json()['token']}"
    return c


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=120, help="压迫轮数（P6 目标 > 110）")
    args = ap.parse_args()
    rounds = args.rounds

    tmp = Path(tempfile.mkdtemp(prefix="st_f08_race_"))
    db_path = tmp / "race.db"
    _bootstrap_db(db_path)

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ)
    env["SEEDTRIAL_DB"] = str(db_path)
    env["SEEDTRIAL_STATIC"] = str(ROOT / "frontend")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    violations: list[str] = []
    try:
        _wait_health(base)
        import httpx  # noqa: F401  (确保依赖在场)

        anon = httpx.Client(base_url=base, timeout=10.0)
        a = _login(base, "dispatcher")
        b = _login(base, "dispatcher2")

        seasons = a.get("/api/trials/seasons").json()["items"]
        sid = [s for s in seasons if s["code"] == "SQ-2025A"][0]["id"]
        varieties = a.get("/api/trials/varieties").json()["items"]
        vid = [v for v in varieties if v["code"] == "VN-RY-01"][0]["id"]
        lock_key = f"草案升正互斥:{sid}:{vid}"

        up = a.post("/api/dus/reviews", json={
            "season_id": sid, "variety_id": vid,
            "specificity": 0.9, "uniformity": 0.88, "stability": 0.82,
        })
        assert up.status_code == 200, up.text
        seal = a.post(f"/api/dus/{up.json()['id']}/seal")
        assert seal.status_code == 200, seal.text

        import sqlite3

        def reset_round() -> None:
            with sqlite3.connect(db_path) as conn:
                conn.execute("DELETE FROM certificates")
                conn.execute("DELETE FROM row_locks")

        def racer(client, tag: str, barrier: threading.Barrier, out: dict) -> None:
            barrier.wait()  # 对齐抢锁
            acq = client.post("/api/locks/acquire", json={"lock_key": lock_key, "ttl_seconds": 300})
            barrier.wait()  # 对齐升正：持锁/缺锁两路同窗，败方必留争用痕
            promo = client.post("/api/certificates/promote", json={"season_id": sid, "variety_id": vid})
            if acq.status_code == 200:
                client.post("/api/locks/release", json={"lock_key": lock_key})
            out[tag] = {"acquire": acq.status_code, "promote": promo.status_code}

        for rnd in range(1, rounds + 1):
            reset_round()
            for i in range(2):
                d = a.post("/api/certificates/draft", json={
                    "season_id": sid, "variety_id": vid, "conclusion": f"压迫草案{rnd}-{i + 1}",
                })
                assert d.status_code == 200, d.text
            barrier = threading.Barrier(2)
            out: dict = {}
            t1 = threading.Thread(target=racer, args=(a, "A", barrier, out))
            t2 = threading.Thread(target=racer, args=(b, "B", barrier, out))
            t1.start()
            t2.start()
            t1.join()
            t2.join()

            promotes = [v["promote"] for v in out.values() if v["promote"] is not None]
            winners = [s for s in promotes if s == 200]
            if len(winners) != 1:
                violations.append(f"轮{rnd}: 升正成功数={len(winners)}（须恰为1）out={out}")
            certs = anon.get("/api/certificates", params={"season_id": sid},
                             headers={"Authorization": a.headers["Authorization"]}).json()["items"]
            mine = [c for c in certs if c["variety_id"] == vid]
            formal = [c for c in mine if c["cert_kind"] == "formal"]
            drafts = [c for c in mine if c["cert_kind"] == "draft"]
            if len(formal) != 1 or drafts:
                violations.append(f"轮{rnd}: 双影残留 formal={len(formal)} draft={len(drafts)}")
            elif not CLEAN_CERT_NO.match(formal[0]["cert_no"] or ""):
                violations.append(f"轮{rnd}: 影子证号 {formal[0]['cert_no']!r}")
            if rnd % 30 == 0:
                print(f"  …已压 {rnd}/{rounds} 轮，违规 {len(violations)}")

        traces = a.get("/api/audit/logs", params={"action": "争用失败", "limit": 300}).json()["items"]
        trace_n = sum(1 for t in traces if lock_key in t["target"])
        if trace_n < rounds:
            violations.append(f"升正锁争用痕 {trace_n} 条 < 轮数 {rounds}（败方须每轮留痕）")
        gate = a.get("/api/audit/cert_shadows", params={"season_id": sid}).json()
        row = [x for x in gate["items"] if x["variety_id"] == vid][0]
        if not row["cleared"]:
            violations.append(f"消影闸终态未清: {row}")

        print(f"\n===== race_st_f08_dual 汇总 =====")
        print(f"轮数: {rounds}（P6 压迫目标 > 110: {'达成' if rounds > 110 else '未达成'}）")
        print(f"升正锁争用痕: {trace_n} 条")
        print(f"消影闸终态: formal={row['formal_n']} draft={row['draft_n']} cleared={row['cleared']}")
        if rounds <= 110:
            violations.append("压迫轮数未达 P6 目标（须 > 110）")
        if violations:
            print(f"违规 {len(violations)} 项:")
            for v in violations[:20]:
                print(f"  ✗ {v}")
            return 1
        print("违规 0 项：两路抢锁无双成，正式册单行干净主号，草案册清零。")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
