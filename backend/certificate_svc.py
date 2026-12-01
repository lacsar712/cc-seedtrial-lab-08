"""审定证书：正式须已封存 DUS；支持影子草案与升正。

取舍册·消影落库：钉死甲路径——升正同事务删掉草案、只留一行正式，
任一步失败整笔回滚，正式册不出现脏影；禁半删半留，乙路径独立消影清单弃用。
升正班禁旁门：已有正式证禁再发证、禁再落草案、禁重复升正。
"""
from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from auth import AuthHeader, require_dispatcher, require_user
from db import connect, now_iso, sealed_dus_for_variety, write_audit, write_history
from i18n_labels import decorate_cert_item

router = APIRouter(tags=["certificate"])

SHADOW_CERT_NO = re.compile(r"-P\d+$")


def promote_lock_key(season_id: int, variety_id: int) -> str:
    return f"草案升正互斥:{season_id}:{variety_id}"


class FormalCertIn(BaseModel):
    season_id: int
    variety_id: int
    conclusion: str = Field(min_length=2, max_length=200)


class DraftCertIn(BaseModel):
    season_id: int
    variety_id: int
    conclusion: str = Field(min_length=2, max_length=200)


class PromoteIn(BaseModel):
    season_id: int
    variety_id: int


def _next_cert_no(conn, season_id: int) -> str:
    n = conn.execute(
        "SELECT COUNT(*) c FROM certificates WHERE season_id=? AND cert_kind='formal'",
        (season_id,),
    ).fetchone()["c"]
    return f"CERT-{season_id}-{n + 1:04d}"


@router.get("/api/certificates")
def list_certs(authorization: AuthHeader, season_id: int | None = None):
    require_user(authorization)
    with connect() as conn:
        if season_id:
            rows = conn.execute(
                """SELECT c.*, v.code AS variety_code, v.name AS variety_name, ts.code AS season_code
                   FROM certificates c
                   JOIN varieties v ON v.id=c.variety_id
                   JOIN trial_seasons ts ON ts.id=c.season_id
                   WHERE c.season_id=? ORDER BY c.id DESC""",
                (season_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT c.*, v.code AS variety_code, v.name AS variety_name, ts.code AS season_code
                   FROM certificates c
                   JOIN varieties v ON v.id=c.variety_id
                   JOIN trial_seasons ts ON ts.id=c.season_id
                   ORDER BY c.id DESC LIMIT 200"""
            ).fetchall()
    # 联查影子与正式：同品种多正式、-P 影子证号、正式草案并存皆标疑影，证书页不得映假绿
    formal_n: dict[tuple, int] = {}
    for r in rows:
        if r["cert_kind"] == "formal":
            key = (r["season_id"], r["variety_id"])
            formal_n[key] = formal_n.get(key, 0) + 1
    items = []
    for r in rows:
        item = decorate_cert_item(dict(r))
        n = formal_n.get((r["season_id"], r["variety_id"]), 0)
        suspect = False
        if r["cert_kind"] == "formal" and (n > 1 or SHADOW_CERT_NO.search(r["cert_no"] or "")):
            suspect = True
        if r["cert_kind"] == "draft" and n > 0:
            suspect = True
        item["shadow_suspect"] = suspect
        items.append(item)
    return {"items": items}


@router.post("/api/certificates/draft")
def draft_cert(body: DraftCertIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        formal = conn.execute(
            """SELECT COUNT(*) c FROM certificates
               WHERE season_id=? AND variety_id=? AND cert_kind='formal'""",
            (body.season_id, body.variety_id),
        ).fetchone()["c"]
        if formal:
            raise HTTPException(409, "已有正式审定证，禁止再落草案双影")
        cur = conn.execute(
            """INSERT INTO certificates(season_id,variety_id,dus_id,cert_no,cert_kind,conclusion,created_at,created_by)
               VALUES (?,?,?,?,?,?,?,?)""",
            (body.season_id, body.variety_id, None, None, "draft", body.conclusion, now_iso(), user),
        )
        write_audit(conn, user, "审定草案", f"var:{body.variety_id}", {})
        conn.commit()
    return {"id": cur.lastrowid, "cert_kind": "draft"}


@router.post("/api/certificates/promote")
def promote_draft(body: PromoteIn, authorization: AuthHeader):
    """升正消影闸：持「草案升正互斥」锁方可升正；同事务删草案只留一行正式。"""
    user = require_dispatcher(authorization)
    lock_key = promote_lock_key(body.season_id, body.variety_id)
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        holder = conn.execute(
            "SELECT holder FROM row_locks WHERE lock_key=?", (lock_key,)
        ).fetchone()
        if not holder or holder["holder"] != user:
            # 败方仅记升正锁争用痕，正式册位禁写
            write_audit(
                conn,
                user,
                "争用失败",
                lock_key,
                {
                    "season_id": body.season_id,
                    "variety_id": body.variety_id,
                    "holder": holder["holder"] if holder else None,
                },
            )
            conn.commit()
            raise HTTPException(409, "未持草案升正互斥锁，禁止升正；仅记争用痕")
        sealed = sealed_dus_for_variety(conn, body.season_id, body.variety_id)
        if not sealed:
            raise HTTPException(409, "无已封存 DUS，不可升正审定证")
        formal = conn.execute(
            """SELECT COUNT(*) c FROM certificates
               WHERE season_id=? AND variety_id=? AND cert_kind='formal'""",
            (body.season_id, body.variety_id),
        ).fetchone()["c"]
        if formal:
            raise HTTPException(409, "已有正式审定证，升正旁门已锁")
        drafts = conn.execute(
            """SELECT * FROM certificates WHERE season_id=? AND variety_id=? AND cert_kind='draft'
               ORDER BY id ASC""",
            (body.season_id, body.variety_id),
        ).fetchall()
        if not drafts:
            raise HTTPException(404, "无可升正草案")
        keep = drafts[0]
        cert_no = _next_cert_no(conn, body.season_id)
        conn.execute(
            """UPDATE certificates SET cert_kind='formal', dus_id=?, cert_no=?, created_by=?
               WHERE id=?""",
            (sealed["id"], cert_no, user, keep["id"]),
        )
        removed = [d["id"] for d in drafts[1:]]
        for d in drafts[1:]:
            conn.execute("DELETE FROM certificates WHERE id=?", (d["id"],))
        write_history(conn, "certificates", keep["id"], "cert_kind", "draft", "formal", user)
        write_audit(
            conn,
            user,
            "草案升正",
            f"var:{body.variety_id}",
            {"cert_no": cert_no, "kept_draft_id": keep["id"]},
        )
        write_audit(
            conn,
            user,
            "草案消影",
            f"var:{body.variety_id}",
            {"cert_no": cert_no, "removed_draft_ids": removed, "kept_draft_id": keep["id"]},
        )
        conn.commit()
    return {"promoted": 1, "cert_no": cert_no, "removed_drafts": len(removed)}


@router.post("/api/certificates/post_formal")
def post_formal(body: FormalCertIn, authorization: AuthHeader):
    """正式发证：未封存 DUS 则整笔拒写，正式证零增；已有正式或草案未消影皆旁门，锁死。"""
    user = require_dispatcher(authorization)
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        sealed = sealed_dus_for_variety(conn, body.season_id, body.variety_id)
        if not sealed:
            raise HTTPException(409, "未封存 DUS，禁止正式审定证回写")
        existing = conn.execute(
            """SELECT COUNT(*) c FROM certificates
               WHERE season_id=? AND variety_id=? AND cert_kind='formal'""",
            (body.season_id, body.variety_id),
        ).fetchone()["c"]
        if existing:
            raise HTTPException(409, "已有正式审定证，禁止旁门再发")
        drafts = conn.execute(
            """SELECT COUNT(*) c FROM certificates
               WHERE season_id=? AND variety_id=? AND cert_kind='draft'""",
            (body.season_id, body.variety_id),
        ).fetchone()["c"]
        if drafts:
            raise HTTPException(409, "存在影子草案，须走升正消影闸，禁止旁门直发")
        before = conn.execute(
            """SELECT COUNT(*) c FROM certificates
               WHERE season_id=? AND variety_id=? AND cert_kind='formal'""",
            (body.season_id, body.variety_id),
        ).fetchone()["c"]
        cert_no = _next_cert_no(conn, body.season_id)
        cur = conn.execute(
            """INSERT INTO certificates(season_id,variety_id,dus_id,cert_no,cert_kind,conclusion,created_at,created_by)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                body.season_id,
                body.variety_id,
                sealed["id"],
                cert_no,
                "formal",
                body.conclusion,
                now_iso(),
                user,
            ),
        )
        after = conn.execute(
            """SELECT COUNT(*) c FROM certificates
               WHERE season_id=? AND variety_id=? AND cert_kind='formal'""",
            (body.season_id, body.variety_id),
        ).fetchone()["c"]
        write_audit(
            conn,
            user,
            "正式审定发证",
            cert_no,
            {"before": before, "after": after, "dus_id": sealed["id"]},
        )
        conn.commit()
    return {
        "id": cur.lastrowid,
        "cert_no": cert_no,
        "formal_before": before,
        "formal_after": after,
        "dus_id": sealed["id"],
    }
