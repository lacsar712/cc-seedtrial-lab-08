"""试验季报表：性状覆盖、DUS 进度、证书账实对照。"""
from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException

from auth import AuthHeader, require_user
from db import connect
from models import TRAIT_CODES
from policies import check_phenotype_coverage, dus_pillar_labels

router = APIRouter(tags=["report"])

SHADOW_CERT_NO = re.compile(r"-P\d+$")


@router.get("/api/reports/season/{season_id}/coverage")
def phenotype_coverage(season_id: int, authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        season = conn.execute("SELECT * FROM trial_seasons WHERE id=?", (season_id,)).fetchone()
        if not season:
            raise HTTPException(404, "试验季不存在")
        entries = conn.execute(
            """SELECT te.variety_id, v.code, v.name
               FROM trial_entries te JOIN varieties v ON v.id=te.variety_id
               WHERE te.season_id=? AND te.entry_role='candidate'""",
            (season_id,),
        ).fetchall()
        rows = []
        for e in entries:
            codes = {
                r["trait_code"]
                for r in conn.execute(
                    """SELECT DISTINCT pr.trait_code FROM phenotype_records pr
                       JOIN field_plots fp ON fp.id=pr.plot_id
                       JOIN trial_entries te ON te.id=fp.entry_id
                       WHERE fp.season_id=? AND te.variety_id=?""",
                    (season_id, e["variety_id"]),
                ).fetchall()
            }
            missing = check_phenotype_coverage(codes)
            rows.append(
                {
                    "variety_code": e["code"],
                    "variety_name": e["name"],
                    "covered": sorted(codes),
                    "missing": missing,
                    "complete": len(missing) == 0,
                }
            )
    return {
        "season": dict(season),
        "required_traits": list(TRAIT_CODES),
        "rows": rows,
    }


@router.get("/api/reports/season/{season_id}/dus_progress")
def dus_progress(season_id: int, authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        total = conn.execute(
            "SELECT COUNT(*) c FROM trial_entries WHERE season_id=? AND entry_role='candidate'",
            (season_id,),
        ).fetchone()["c"]
        by_status = conn.execute(
            """SELECT status, COUNT(*) c FROM dus_reviews WHERE season_id=? GROUP BY status""",
            (season_id,),
        ).fetchall()
        sealed = conn.execute(
            "SELECT COUNT(*) c FROM dus_reviews WHERE season_id=? AND status='sealed'",
            (season_id,),
        ).fetchone()["c"]
    return {
        "season_id": season_id,
        "candidates": total,
        "sealed": sealed,
        "by_status": {r["status"]: r["c"] for r in by_status},
        "pillars": dus_pillar_labels(),
        "ready_ratio": round(sealed / total, 3) if total else 0.0,
    }


@router.get("/api/reports/season/{season_id}/cert_ledger")
def cert_ledger(season_id: int, authorization: AuthHeader):
    """正式证与草案对照，便于发现双影或漏升正。"""
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT v.code AS variety_code, v.name AS variety_name,
                      SUM(CASE WHEN c.cert_kind='formal' THEN 1 ELSE 0 END) AS formal_n,
                      SUM(CASE WHEN c.cert_kind='draft' THEN 1 ELSE 0 END) AS draft_n,
                      SUM(CASE WHEN c.cert_kind='voided' THEN 1 ELSE 0 END) AS voided_n,
                      GROUP_CONCAT(CASE WHEN c.cert_kind='formal' THEN c.cert_no END) AS formal_nos
               FROM varieties v
               JOIN trial_entries te ON te.variety_id=v.id AND te.season_id=?
               LEFT JOIN certificates c ON c.variety_id=v.id AND c.season_id=?
               GROUP BY v.id
               ORDER BY v.code""",
            (season_id, season_id),
        ).fetchall()
    items = []
    dual = []
    for r in rows:
        x = dict(r)
        nos = [n for n in (x.pop("formal_nos") or "").split(",") if n]
        bases = [SHADOW_CERT_NO.sub("", n) for n in nos]
        reasons = []
        if x["formal_n"] and x["draft_n"]:
            reasons.append("正式草案并存")
        if x["formal_n"] > 1:
            reasons.append("一品种多正式")
        if len(set(bases)) != len(bases):
            reasons.append("同号双影")
        if any(SHADOW_CERT_NO.search(n) for n in nos):
            reasons.append("影子证号未消")
        x["formal_cert_nos"] = nos
        x["shadow_reasons"] = reasons
        items.append(x)
        if reasons:
            dual.append(x)
    return {"season_id": season_id, "items": items, "dual_shadow_suspects": dual}


@router.get("/api/reports/global/summary")
def global_summary(authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        open_seasons = conn.execute(
            "SELECT COUNT(*) c FROM trial_seasons WHERE status='open'"
        ).fetchone()["c"]
        sealed_dus = conn.execute(
            "SELECT COUNT(*) c FROM dus_reviews WHERE status='sealed'"
        ).fetchone()["c"]
        formal = conn.execute(
            "SELECT COUNT(*) c FROM certificates WHERE cert_kind='formal'"
        ).fetchone()["c"]
        pheno = conn.execute("SELECT COUNT(*) c FROM phenotype_records").fetchone()["c"]
        audits = conn.execute("SELECT COUNT(*) c FROM audit_logs").fetchone()["c"]
    return {
        "open_seasons": open_seasons,
        "sealed_dus": sealed_dus,
        "formal_certs": formal,
        "phenotype_rows": pheno,
        "audit_rows": audits,
        "domain": "其它垂类·种业审定田间试验",
    }


def _gap_label(missing: list[str]) -> str:
    if not missing:
        return "核心性状齐套"
    return "缺 " + "、".join(missing)


@router.get("/api/reports/season/{season_id}/trait_gaps")
def trait_gaps(season_id: int, authorization: AuthHeader):
    """按入试品种列出核心性状缺口，供田间本册与 DUS 页对照。"""
    require_user(authorization)
    core = ("plant_height", "ear_length", "grain_color", "disease_score")
    with connect() as conn:
        season = conn.execute(
            "SELECT id, code, status FROM trial_seasons WHERE id=?", (season_id,)
        ).fetchone()
        if not season:
            raise HTTPException(404, "试验季不存在")
        varieties = conn.execute(
            """SELECT v.id, v.code, v.name FROM varieties v
               JOIN trial_entries te ON te.variety_id=v.id AND te.season_id=?
               ORDER BY v.code""",
            (season_id,),
        ).fetchall()
        gaps = []
        for v in varieties:
            present = {
                r["trait_code"]
                for r in conn.execute(
                    """SELECT DISTINCT trait_code FROM phenotype_records
                       WHERE season_id=? AND variety_id=?""",
                    (season_id, v["id"]),
                ).fetchall()
            }
            missing = [c for c in core if c not in present]
            gaps.append(
                {
                    "variety_id": v["id"],
                    "variety_code": v["code"],
                    "variety_name": v["name"],
                    "missing_traits": missing,
                    "gap_label": _gap_label(missing),
                    "complete": not missing,
                }
            )
    incomplete = [g for g in gaps if not g["complete"]]
    return {
        "season": dict(season),
        "core_traits": list(core),
        "items": gaps,
        "incomplete_count": len(incomplete),
    }
