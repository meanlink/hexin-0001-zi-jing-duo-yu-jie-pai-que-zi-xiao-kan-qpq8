"""Vote tally, candidate ranking, and receipt intake rules."""
import pytest
from fastapi import HTTPException

from glyph.receipts import record, tally, vote_tally
from glyph.retrieval import retrieve
from glyph.review import rank_candidates, review_rows
from glyph.schemas import ReceiptForm

PROOF = {
    "code": "SQ-102", "location": "松桥东巷", "copy_text": "东巷",
    "use_kind": "commercial", "revision": 1, "state": "locked",
    "locked_by": "admin@demo.test", "locked_at": "2026-11-29 09:36:00",
}
FACES = [
    {"code": "MING-A", "family": "松桥明体", "license_kind": "open",
     "coverage": "东巷", "specimen": "东巷 指示", "font_file": "songqiao-ming.otf"},
    {"code": "MING-B", "family": "云隅碑宋", "license_kind": "public_only",
     "coverage": "东巷", "specimen": "东巷", "font_file": "yunyu-song.otf"},
]
ASSIGNMENTS = [
    {"proof_code": "SQ-102", "glyph": "东", "face_code": "MING-A"},
    {"proof_code": "SQ-102", "glyph": "巷", "face_code": "MING-A"},
]


class FakeDb:
    def __init__(self, proofs=(), typefaces=(), assignments=(), receipts=(), proposals=()):
        self.proofs = list(proofs)
        self.typefaces = list(typefaces)
        self.assignments = list(assignments)
        self.receipts = list(receipts)
        self.proposals = list(proposals)

    def one(self, sql, params=()):
        rows = self.all(sql, params)
        return rows[0] if rows else None

    def all(self, sql, params=()):
        if "JOIN proofs" in sql:
            return [
                {**row, "use_kind": self._use_of(row["proof_code"])}
                for row in self.receipts
                if self._use_of(row["proof_code"]) == params[0]
            ]
        if "FROM font_assignments a JOIN typefaces" in sql:
            return [
                {"glyph": link["glyph"], "face_code": face["code"], "family": face["family"],
                 "font_file": face["font_file"], "license_kind": face["license_kind"]}
                for link in self.assignments if link["proof_code"] == params[0]
                for face in self.typefaces if face["code"] == link["face_code"]
            ]
        if "FROM glyph_proposals" in sql:
            return [row for row in self.proposals
                    if row["proof_code"] == params[0] and row["revision"] == params[1]]
        if "FROM proofs" in sql:
            return [row for row in self.proofs if row["code"] == params[0]]
        if "FROM typefaces" in sql and "WHERE" in sql:
            return [row for row in self.typefaces if row["code"] == params[0]]
        if "FROM typefaces" in sql:
            return sorted(self.typefaces, key=lambda row: row["code"])
        if "FROM font_assignments" in sql:
            return [row for row in self.assignments
                    if row["proof_code"] == params[0] and row["glyph"] == params[1]]
        if "MAX(receipt_version)" in sql:
            versions = [row["receipt_version"] for row in self.receipts
                        if row["proof_code"] == params[0] and row["glyph"] == params[1]]
            return [{"latest": max(versions, default=None)}]
        if "receipt_version = %s" in sql:
            return [row for row in self.receipts
                    if row["proof_code"] == params[0] and row["glyph"] == params[1]
                    and row["receipt_version"] == params[2]]
        if "FROM cutting_receipts" in sql:
            return [row for row in self.receipts if row["receipt_no"] == params[0]]
        raise AssertionError(f"unexpected SQL: {sql}")

    def execute(self, sql, params=()):
        assert sql.strip().startswith("INSERT INTO cutting_receipts")
        keys = ("receipt_no", "proof_code", "revision", "glyph", "face_code",
                "receipt_version", "result", "received_by")
        self.receipts.append(dict(zip(keys, params)))
        return 1

    def _use_of(self, code):
        return next(row["use_kind"] for row in self.proofs if row["code"] == code)


def form(receipt_no="RC-1", glyph="东", face_code="MING-A", version=1,
         result="qualified", revision=1):
    return ReceiptForm(receipt_no=receipt_no, revision=revision, glyph=glyph,
                       face_code=face_code, receipt_version=version, result=result)


def db_with_manifest(**overrides):
    proof = {**PROOF, **overrides}
    return FakeDb(proofs=[proof], typefaces=FACES, assignments=ASSIGNMENTS)


def receipt_row(proof="SQ-102", use="commercial", glyph="东", face="MING-A",
                version=1, result="qualified"):
    return {"proof_code": proof, "use_kind": use, "glyph": glyph, "face_code": face,
            "receipt_version": version, "result": result}


# --- tally: latest receipt version per (proof, glyph) decides the vote ---

def test_latest_version_decides_regardless_of_arrival_order():
    rows = [receipt_row(version=2, result="rework"), receipt_row(version=1)]
    assert tally(rows) == {("commercial", "东", "MING-A"): -1}


def test_qualified_plus_rework_minus_withdrawn_clears():
    assert tally([receipt_row(version=1)]) == {("commercial", "东", "MING-A"): 1}
    assert tally([receipt_row(version=1), receipt_row(version=2, result="withdrawn")]) == \
        {("commercial", "东", "MING-A"): 0}


def test_tally_groups_by_use_kind_glyph_and_face():
    rows = [
        receipt_row(proof="SQ-1", use="commercial", glyph="东", face="MING-A"),
        receipt_row(proof="SQ-2", use="public", glyph="东", face="MING-A"),
        receipt_row(proof="SQ-3", use="commercial", glyph="东", face="MING-B", result="rework"),
        receipt_row(proof="SQ-4", use="commercial", glyph="巷", face="MING-A"),
    ]
    assert tally(rows) == {
        ("commercial", "东", "MING-A"): 1,
        ("public", "东", "MING-A"): 1,
        ("commercial", "东", "MING-B"): -1,
        ("commercial", "巷", "MING-A"): 1,
    }


# --- rank_candidates: votes first, similarity breaks ties, top three ---

def covered():
    return [
        {"code": "FA", "family": "甲", "eligible": True},
        {"code": "FB", "family": "乙", "eligible": True},
        {"code": "FC", "family": "丙", "eligible": True},
        {"code": "FD", "family": "丁", "eligible": True},
        {"code": "FE", "family": "戊", "eligible": False},
    ]


def test_votes_outrank_similarity_and_cut_to_three():
    ranked = rank_candidates(covered(), {("巷", "FB"): 2},
                             {"FA": 0.9, "FB": 0.1, "FC": 0.8, "FD": 0.7}, "巷")
    assert [item["face_code"] for item in ranked] == ["FB", "FA", "FC"]
    assert ranked[0]["net_votes"] == 2


def test_tied_votes_fall_back_to_similarity():
    ranked = rank_candidates(covered(), {("巷", "FA"): 1, ("巷", "FB"): 1},
                             {"FA": 0.5, "FB": 0.8}, "巷")
    assert [item["face_code"] for item in ranked][:2] == ["FB", "FA"]


def test_missing_similarity_ranks_last_among_tied_votes():
    ranked = rank_candidates(covered(), {}, {"FC": 0.3}, "巷")
    assert [item["face_code"] for item in ranked] == ["FC", "FA", "FB"]
    assert ranked[1]["similarity"] is None


def test_unlicensed_faces_never_rank():
    ranked = rank_candidates(covered(), {("巷", "FE"): 9}, {"FE": 1.0}, "巷")
    assert all(item["face_code"] != "FE" for item in ranked)


# --- record: only receipts matching the issued manifest count ---

def test_qualified_receipt_counts_once_received():
    outcome = record(db_with_manifest(), "SQ-102", form(), "operator@demo.test")
    assert outcome["effective"] and not outcome["duplicated"]
    assert outcome["net_votes"] == 1


def test_retry_of_same_receipt_never_double_counts():
    db = db_with_manifest()
    record(db, "SQ-102", form(), "operator@demo.test")
    again = record(db, "SQ-102", form(), "operator@demo.test")
    assert again["duplicated"] and again["net_votes"] == 1
    assert len(db.receipts) == 1


def test_same_receipt_no_with_different_content_conflicts():
    db = db_with_manifest()
    record(db, "SQ-102", form(), "operator@demo.test")
    with pytest.raises(HTTPException) as error:
        record(db, "SQ-102", form(result="rework"), "operator@demo.test")
    assert error.value.status_code == 409


def test_out_of_order_older_version_stays_inert():
    db = db_with_manifest()
    record(db, "SQ-102", form(receipt_no="RC-2", version=2, result="rework"), "op@demo.test")
    stale = record(db, "SQ-102", form(receipt_no="RC-1", version=1), "op@demo.test")
    assert not stale["effective"]
    assert stale["net_votes"] == -1
    assert vote_tally(db, "commercial") == {("东", "MING-A"): -1}


def test_newer_version_overrides_and_withdrawal_clears():
    db = db_with_manifest()
    assert record(db, "SQ-102", form(version=1), "op@demo.test")["net_votes"] == 1
    cleared = record(db, "SQ-102", form(receipt_no="RC-2", version=2, result="withdrawn"), "op@demo.test")
    assert cleared["effective"] and cleared["net_votes"] == 0
    rework = record(db, "SQ-102", form(receipt_no="RC-3", version=3, result="rework"), "op@demo.test")
    assert rework["net_votes"] == -1


def test_same_version_with_another_receipt_no_conflicts():
    db = db_with_manifest()
    record(db, "SQ-102", form(), "operator@demo.test")
    with pytest.raises(HTTPException) as error:
        record(db, "SQ-102", form(receipt_no="RC-9"), "operator@demo.test")
    assert error.value.status_code == 409


@pytest.mark.parametrize("field,value", [
    ("face_code", "MING-B"),   # 回单字体与切割单不符
    ("glyph", "西"),           # 回单字符不在切割单上
    ("revision", 2),           # 回单版本与签发切割单不符
])
def test_receipt_mismatching_manifest_is_rejected(field, value):
    with pytest.raises(HTTPException) as error:
        record(db_with_manifest(), "SQ-102", form(**{field: value}), "operator@demo.test")
    assert error.value.status_code == 409


def test_receipt_before_manifest_issued_is_rejected():
    with pytest.raises(HTTPException) as error:
        record(db_with_manifest(state="draft", locked_by=None, locked_at=None),
               "SQ-102", form(), "operator@demo.test")
    assert error.value.status_code == 409


# --- retrieve: every eligible face keeps its similarity for read-time re-ranking ---

def test_retrieve_scores_all_eligible_faces_without_cutting():
    faces = [
        {"code": "F1", "specimen": "东巷 东巷 指示", "coverage": "东巷", "license_kind": "open"},
        {"code": "F2", "specimen": "东门 指示", "coverage": "东门", "license_kind": "open"},
        {"code": "F3", "specimen": "东北 方向", "coverage": "东北", "license_kind": "open"},
        {"code": "F4", "specimen": "东 南 西 北", "coverage": "东南西北", "license_kind": "open"},
        {"code": "F5", "specimen": "东巷", "coverage": "东巷", "license_kind": "public_only"},
    ]
    rows = retrieve("东", "commercial", faces)
    assert [row["rank"] for row in rows] == [1, 2, 3, 4]
    assert {row["face_code"] for row in rows} == {"F1", "F2", "F3", "F4"}
    assert all(0 <= row["similarity"] <= 1 for row in rows)


def test_retrieve_skips_faces_without_coverage_or_license():
    faces = [
        {"code": "F1", "specimen": "东巷", "coverage": "东巷", "license_kind": "open"},
        {"code": "F2", "specimen": "东巷", "coverage": "东巷", "license_kind": "public_only"},
        {"code": "F3", "specimen": "西门", "coverage": "西门", "license_kind": "open"},
    ]
    assert [row["face_code"] for row in retrieve("东", "commercial", faces)] == ["F1"]
    public_rows = retrieve("东", "public", faces)
    assert {row["face_code"] for row in public_rows} == {"F1", "F2"}


# --- review_rows: fresh receipts reorder the page without a worker run ---

def review_fixture():
    faces = [
        {"code": "FA", "family": "甲", "license_kind": "open",
         "coverage": "东巷", "specimen": "东巷", "font_file": "a.otf"},
        {"code": "FB", "family": "乙", "license_kind": "open",
         "coverage": "东巷", "specimen": "东巷", "font_file": "b.otf"},
    ]
    proposals = [
        {"proof_code": "SQ-102", "revision": 1, "glyph": glyph,
         "face_code": face, "rank": rank, "similarity": similarity}
        for glyph in "东巷"
        for rank, (face, similarity) in enumerate((("FA", 0.9), ("FB", 0.1)), 1)
    ]
    draft = {**PROOF, "state": "draft", "locked_by": None, "locked_at": None}
    other = {**PROOF, "code": "SQ-200", "state": "locked"}
    return draft, FakeDb(proofs=[draft, other], typefaces=faces, proposals=proposals)


def test_review_rows_rerank_by_fresh_votes_without_worker_run():
    draft, db = review_fixture()
    before = review_rows(db, draft)
    assert [item["face_code"] for item in before[0]["proposals"]] == ["FA", "FB"]
    # 另一张已签发切割单的回单收妥，样张检索并未重跑
    db.receipts.append({"receipt_no": "RC-7", "proof_code": "SQ-200", "revision": 1,
                        "glyph": "东", "face_code": "FB", "receipt_version": 1,
                        "result": "qualified", "received_by": "op@demo.test"})
    after = review_rows(db, draft)
    assert [item["face_code"] for item in after[0]["proposals"]] == ["FB", "FA"]
    assert after[0]["proposals"][0]["net_votes"] == 1
    # 没有新票的「巷」仍按样张相似度排
    assert [item["face_code"] for item in after[1]["proposals"]] == ["FA", "FB"]


def test_review_rows_rank_by_votes_before_any_retrieval():
    draft, db = review_fixture()
    db.proposals.clear()  # 检索任务还在跑，相似度尚未入库
    db.receipts.append({"receipt_no": "RC-8", "proof_code": "SQ-200", "revision": 1,
                        "glyph": "巷", "face_code": "FB", "receipt_version": 1,
                        "result": "rework", "received_by": "op@demo.test"})
    rows = review_rows(db, draft)
    lane = {item["face_code"]: item for item in rows[1]["proposals"]}
    assert rows[1]["proposals"][0]["face_code"] == "FA"
    assert lane["FB"]["net_votes"] == -1
    assert lane["FB"]["similarity"] is None
