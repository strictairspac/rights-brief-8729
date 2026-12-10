from app.errors import BusinessError, Conflict, Missing
from app.inventory import change_number, rows_at_head, snapshot_digest
from app.jsoncodec import dump, integer, load
from app.policies import get
from app.postings import build


def active(db):
    row = db.execute("SELECT releases.* FROM releases JOIN live USING(generation)").fetchone()
    return dict(row) if row else None


def require_generation(db, expected):
    integer(expected, "expected_generation")
    current = active(db)
    observed = current["generation"] if current else 0
    if observed != expected:
        raise Conflict("Publication changed", details={"generation": observed})
    return current


def get_release(db, generation):
    integer(generation, "generation", 1)
    row = db.execute("SELECT * FROM releases WHERE generation=?", (generation,)).fetchone()
    if row is None:
        raise Missing("Release does not exist")
    return dict(row)


def all_releases(db):
    return [dict(row) for row in db.execute("SELECT * FROM releases ORDER BY generation DESC LIMIT 100")]


def materialized(db, generation):
    return [(row["document_id"], row["sequence"], load(row["body"])) for row in db.execute(
        "SELECT * FROM release_documents WHERE generation=? ORDER BY document_id", (generation,))]


def checked_snapshot(db, release):
    rows = materialized(db, release["generation"])
    if snapshot_digest(rows) != release["checksum"]:
        raise Conflict("Published snapshot does not match its checksum")
    return rows


def contract_of(body):
    """The book a record belongs to: a contract is its own book, a clause follows its contract."""
    if body.get("kind") == "contract":
        return body.get("id")
    return body.get("contract")


def works_map(records):
    """各书实际在用的版次：每张合同当前的修订号。"""
    return {body["id"]: {"work": body.get("work"), "revision": body.get("revision")}
            for _, _, body in records if body.get("kind") == "contract"}


def live_works(db, generation):
    return works_map(materialized(db, generation))


def partial_records(db, previous, contracts):
    """分书上线：所选书目取草稿新版，未选书目留在当前线上旧版。"""
    selected = set(contracts)
    head = rows_at_head(db)
    live = materialized(db, previous["generation"]) if previous else []
    known = {body["id"] for _, _, body in [*head, *live] if body.get("kind") == "contract"}
    unknown = sorted(selected - known)
    if unknown:
        raise BusinessError("Unknown contract in the go-live selection", details={"contracts": unknown})
    records = [row for row in head if (owner := contract_of(row[2])) is None or owner in selected]
    covered = {key for key, _, _ in records}
    for key, sequence, body in live:
        owner = contract_of(body)
        if key not in covered and owner is not None and owner not in selected:
            records.append((key, sequence, body))
    return sorted(records, key=lambda row: row[0])


def publish(db, revision, expected, actor, reason="publish", target=None, contracts=None):
    previous = require_generation(db, expected)
    get(db, revision)
    if contracts is not None and target is not None:
        raise BusinessError("Rollback cannot select books")
    if target is not None:
        template = checked_snapshot(db, get_release(db, target))
        current_by_id = {key: (seq, body) for key, seq, body in rows_at_head(db)}
        # A new value, ACL or withdrawal supersedes the historical value even during rollback.
        records = [(key, *current_by_id[key]) for key, _, _ in template if key in current_by_id]
    elif contracts is not None:
        records = partial_records(db, previous, contracts)
    else:
        records = rows_at_head(db)
    signature = snapshot_digest(records)
    high_water = change_number(db)
    works = works_map(records)
    if previous and reason == "publish" and all(
        previous[key] == value for key, value in
        (("checksum", signature), ("revision", revision), ("high_water", high_water))
    ):
        # 重试或内容未变的签发不重复上线，直接返回当前发布。
        return {**previous, "works": works}
    generation = db.execute(
        "INSERT INTO releases(revision,parent,high_water,checksum,reason,actor) VALUES (?,?,?,?,?,?)",
        (revision, previous["generation"] if previous else None, high_water, signature, reason, actor)
    ).lastrowid
    db.executemany("INSERT INTO release_documents VALUES (?,?,?,?)",
                   [(generation, key, sequence, dump(body)) for key, sequence, body in records])
    build(db, generation, previous["generation"] if previous else None, records)
    db.execute("INSERT INTO live VALUES (1,?) ON CONFLICT(singleton) DO UPDATE SET generation=excluded.generation",
               (generation,))
    return {**get_release(db, generation), "works": works}
