"""审计与变更历史；兼证书消影闸（联查影子与正式）。"""
from __future__ import annotations

import re

from fastapi import APIRouter, Query

from auth import AuthHeader, require_user
from db import connect

router = APIRouter(tags=["audit"])

SHADOW_CERT_NO = re.compile(r"-P\d+$")


@router.get("/api/audit/logs")
def audit_logs(
    authorization: AuthHeader,
    limit: int = Query(80, ge=1, le=300),
    action: str | None = None,
):
    require_user(authorization)
    clauses = ["1=1"]
    params: list = []
    if action:
        clauses.append("action=?")
        params.append(action)
    sql = "SELECT * FROM audit_logs WHERE " + " AND ".join(clauses) + " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.get("/api/audit/history")
def change_history(authorization: AuthHeader, table: str | None = None, limit: int = 80):
    require_user(authorization)
    with connect() as conn:
        if table:
            rows = conn.execute(
                "SELECT * FROM change_history WHERE table_name=? ORDER BY id DESC LIMIT ?",
                (table, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM change_history ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.get("/api/audit/cert_shadows")
def cert_shadows(authorization: AuthHeader, season_id: int):
    """消影闸：联查影子与正式，按品种给出消影状态、消影留痕与升正锁争用痕。"""
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT v.id AS variety_id, v.code AS variety_code, v.name AS variety_name,
                      SUM(CASE WHEN c.cert_kind='formal' THEN 1 ELSE 0 END) AS formal_n,
                      SUM(CASE WHEN c.cert_kind='draft' THEN 1 ELSE 0 END) AS draft_n,
                      GROUP_CONCAT(CASE WHEN c.cert_kind='formal' THEN c.cert_no END) AS formal_nos
               FROM varieties v
               JOIN trial_entries te ON te.variety_id=v.id AND te.season_id=?
               LEFT JOIN certificates c ON c.variety_id=v.id AND c.season_id=?
               GROUP BY v.id ORDER BY v.code""",
            (season_id, season_id),
        ).fetchall()
        purge_rows = conn.execute(
            "SELECT target, COUNT(*) c FROM audit_logs WHERE action='草案消影' GROUP BY target"
        ).fetchall()
        purge_by_target = {r["target"]: r["c"] for r in purge_rows}
        contention = conn.execute(
            "SELECT * FROM audit_logs WHERE action='争用失败' ORDER BY id DESC LIMIT 50"
        ).fetchall()
    items = []
    suspects = []
    for r in rows:
        d = dict(r)
        nos = [x for x in (d.pop("formal_nos") or "").split(",") if x]
        bases = [SHADOW_CERT_NO.sub("", n) for n in nos]
        same_no = len(set(bases)) != len(bases)
        shadow_no = any(SHADOW_CERT_NO.search(n) for n in nos)
        cleared = d["draft_n"] == 0 and d["formal_n"] <= 1 and not same_no and not shadow_no
        d["formal_cert_nos"] = nos
        d["cleared"] = cleared
        d["purge_traces"] = purge_by_target.get(f"var:{d['variety_id']}", 0)
        items.append(d)
        if not cleared:
            suspects.append(
                {
                    "variety_id": d["variety_id"],
                    "variety_code": d["variety_code"],
                    "formal_n": d["formal_n"],
                    "draft_n": d["draft_n"],
                }
            )
    return {
        "season_id": season_id,
        "items": items,
        "dual_shadow_suspects": suspects,
        "contention_traces": [dict(x) for x in contention],
    }
