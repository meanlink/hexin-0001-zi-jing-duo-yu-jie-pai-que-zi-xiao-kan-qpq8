"""Cutter receipts and the vote tally behind the review ranking.

A receipt counts only when its glyph and typeface match the issued cutting
manifest of a locked proof. For each (proof, glyph) the highest receipt
version decides the vote: qualified +1, rework -1, withdrawn 0. Older
versions arriving late are filed without effect, and retried deliveries of
the same receipt never count twice.
"""
from fastapi import HTTPException

from glyph.catalogue import face_by_code
from glyph.models import RECEIPT_SCORE, ProofState, ReceiptResult, required_glyphs
from glyph.proofs import proof_by_code


def tally(rows):
    """Net votes per (use_kind, glyph, face_code) from raw receipt rows.

    Only the highest receipt_version per (proof_code, glyph) contributes, so
    out-of-order older records can never override a newer receipt.
    """
    latest = {}
    for row in rows:
        key = (row["proof_code"], row["glyph"])
        if key not in latest or row["receipt_version"] > latest[key]["receipt_version"]:
            latest[key] = row
    votes = {}
    for row in latest.values():
        key = (row["use_kind"], row["glyph"], row["face_code"])
        votes[key] = votes.get(key, 0) + RECEIPT_SCORE[ReceiptResult(row["result"])]
    return votes


def vote_tally(db, use_kind):
    rows = db.all(
        """SELECT r.proof_code, r.glyph, r.face_code, r.receipt_version, r.result, p.use_kind
           FROM cutting_receipts r JOIN proofs p ON p.code = r.proof_code
           WHERE p.use_kind = %s""",
        (use_kind,),
    )
    return {
        (glyph, face_code): net
        for (_use, glyph, face_code), net in tally(rows).items()
    }


def history(db, code):
    rows = db.all(
        """SELECT receipt_no, proof_code, revision, glyph, face_code, receipt_version,
                  result, received_by, received_at
           FROM cutting_receipts WHERE proof_code = %s
           ORDER BY glyph, receipt_version DESC, receipt_no""",
        (code,),
    )
    latest = {}
    for row in rows:
        latest[row["glyph"]] = max(row["receipt_version"], latest.get(row["glyph"], 0))
    return [
        {**row, "effective": row["receipt_version"] == latest[row["glyph"]]}
        for row in rows
    ]


def record(db, code, form, actor):
    proof = proof_by_code(db, code, lock=True)
    if proof["state"] != ProofState.LOCKED:
        raise HTTPException(409, "切割单尚未签发，回单不能计票")
    if form.revision != proof["revision"]:
        raise HTTPException(409, "回单版本与已签发的切割单不符")
    if form.glyph not in required_glyphs(proof["copy_text"]):
        raise HTTPException(409, "回单字符不在已签发的切割单上")
    face_by_code(db, form.face_code)
    assigned = db.one(
        "SELECT face_code FROM font_assignments WHERE proof_code = %s AND glyph = %s",
        (code, form.glyph),
    )
    if assigned is None or assigned["face_code"] != form.face_code:
        raise HTTPException(409, "回单字体与已签发的切割单不符")
    existing = db.one(
        "SELECT * FROM cutting_receipts WHERE receipt_no = %s",
        (form.receipt_no,),
    )
    if existing:
        same = (
            existing["proof_code"] == code
            and existing["revision"] == form.revision
            and existing["glyph"] == form.glyph
            and existing["face_code"] == form.face_code
            and existing["receipt_version"] == form.receipt_version
            and existing["result"] == form.result
        )
        if not same:
            raise HTTPException(409, "回单编号已登记，内容不一致")
        return _outcome(db, proof, existing, duplicated=True)
    clash = db.one(
        """SELECT receipt_no FROM cutting_receipts
           WHERE proof_code = %s AND glyph = %s AND receipt_version = %s""",
        (code, form.glyph, form.receipt_version),
    )
    if clash:
        raise HTTPException(409, "该字符已有同版本回单，请换用新的回单版本")
    db.execute(
        """INSERT INTO cutting_receipts
           (receipt_no, proof_code, revision, glyph, face_code, receipt_version, result, received_by)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (form.receipt_no, code, form.revision, form.glyph, form.face_code,
         form.receipt_version, form.result, actor),
    )
    row = db.one("SELECT * FROM cutting_receipts WHERE receipt_no = %s", (form.receipt_no,))
    return _outcome(db, proof, row, duplicated=False)


def _outcome(db, proof, row, duplicated):
    latest = db.one(
        """SELECT MAX(receipt_version) AS latest FROM cutting_receipts
           WHERE proof_code = %s AND glyph = %s""",
        (proof["code"], row["glyph"]),
    )["latest"]
    net = vote_tally(db, proof["use_kind"]).get((row["glyph"], row["face_code"]), 0)
    return {
        "receipt": row,
        "duplicated": duplicated,
        "effective": row["receipt_version"] == latest,
        "net_votes": net,
    }
