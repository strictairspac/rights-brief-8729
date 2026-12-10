from threading import Thread
from time import monotonic

from app.domain.contracts import BASE, LANTERN, MAPLE, PRIMARY
from app.errors import BusinessError, Conflict
from tests.support import CatalogCase, PUBLISHER, VIEWER


MAPLE_V2 = {**MAPLE, "revision": 2, "version_day": 80}
MAPLE_V2_CANADA = {**BASE, "id": "DOC-MAP:v2:canada", "version": 2, "territory": "CA",
                   "effect": "allow", "locator": "B.2", "from_day": 80, "until_day": 365,
                   "public_reason": "The second Canadian audio schedule applies within the listed term.",
                   "excerpt": "Annex B second edition keeps Canada and a redacted financial term.",
                   "quote_roles": ["publisher"]}
MAPLE_V2_FRANCE = {**BASE, "id": "DOC-MAP:v2:france", "version": 2, "territory": "FR",
                   "effect": "reserve", "locator": "B.3", "from_day": 80, "until_day": 365,
                   "summary_roles": ["publisher"], "quote_roles": ["publisher"],
                   "public_reason": "The French market reservation continues in the second edition.",
                   "excerpt": "A prior arrangement keeps the French market reserved for partner review."}
LANTERN_V2 = {**LANTERN, "revision": 2, "version_day": 80}
# 错引：加拿大有声需求错挂了美国区条款，核准的勘误稍后送到。
LANTERN_V2_MISCITED = {**BASE, "id": "DOC-LAN:v2:canada", "contract": "DOC-LAN", "version": 2,
                       "territory": "US", "effect": "allow", "locator": "4.3",
                       "from_day": 80, "until_day": 365,
                       "public_reason": "A US schedule was attached where Canada was meant.",
                       "excerpt": "Errata pending: the Canadian schedule should apply instead."}
LANTERN_V2_FIXED = {**LANTERN_V2_MISCITED, "territory": "CA",
                    "public_reason": "Canadian audio rights require a partner's countersignature.",
                    "excerpt": "Canadian audio distribution is reserved until countersignature."}

# 甲乙共用一张签单：甲（DOC-MAP）两章全对，乙（DOC-LAN）有一处错引。
SHEET = [
    [{**PRIMARY, "day": 90}, "DOC-MAP:v2:canada"],
    [{**PRIMARY, "territory": "FR", "day": 90}, None],
    [{**PRIMARY, "text": "Lantern Hours", "day": 90}, "DOC-LAN:v2:canada"],
]


def draft_events(lantern_clause):
    return [
        {"id": "DOC-MAP", "sequence": 2, "record": MAPLE_V2},
        {"id": "DOC-MAP:v2:canada", "sequence": 1, "record": MAPLE_V2_CANADA},
        {"id": "DOC-MAP:v2:france", "sequence": 1, "record": MAPLE_V2_FRANCE},
        {"id": "DOC-LAN", "sequence": 2, "record": LANTERN_V2},
        {"id": "DOC-LAN:v2:canada", "sequence": 1, "record": lantern_clause},
    ]


class ResignPerspectiveTests(CatalogCase):
    def test_publisher_resign_matches_distribution_check(self):
        generation = self.seed()
        # 发行样单核的是发行岗能看到的首条引用：法国保留条款发行岗不可见。
        sheet = [[{**PRIMARY, "territory": "FR", "day": 40 + i}, None] for i in range(24)]
        sheet += [[{**PRIMARY, "day": 40 + i}, "DOC-MAP:v1:canada"] for i in range(24)]
        # 发行实查：发行岗逐张核对，48 张全对。
        for query, expected in sheet:
            result = self.catalog.search(VIEWER, query)
            actual = result["items"][0]["id"] if result["items"] else None
            self.assertEqual(actual, expected)
        # 版权岗复签：命中数要与发行实查相符，也是 48 张。
        report = self.catalog.preview(PUBLISHER, {"examples": sheet})
        self.assertEqual((report["matched"], report["total"]), (48, 48))
        signed = self.edit("publish", {"revision": 1, "expected_generation": generation,
                                       "require_match": True, "examples": sheet}, "resign-48")
        self.assertEqual((signed["sheet"]["matched"], signed["sheet"]["total"]), (48, 48))
        self.assertEqual(signed["generation"], generation)

    def test_eighty_sheet_batch_resigns_within_budget_with_eight_signers(self):
        self.seed()
        queries = [{**PRIMARY, "territory": ["CA", "GB", "US", "FR"][i % 4], "day": 40 + i % 25}
                   for i in range(80)]
        sheet = []
        for query in queries:  # 发行实查得到每张样单的预期首条
            result = self.catalog.search(VIEWER, query)
            sheet.append([query, result["items"][0]["id"] if result["items"] else None])
        errors = []

        def resign():
            started = monotonic()
            try:
                report = self.catalog.preview(PUBLISHER, {"examples": sheet})
                elapsed = monotonic() - started
                if report["matched"] != 80 or elapsed > 0.8:
                    errors.append({"matched": report["matched"], "elapsed": elapsed})
            except Exception as error:  # noqa: BLE001 - surface any signer failure
                errors.append(error)

        threads = [Thread(target=resign) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(errors, [])


class SplitSigningTests(CatalogCase):
    def test_books_share_one_sheet_but_go_live_separately(self):
        generation = self.seed()
        self.edit("ingest", {"events": draft_events(LANTERN_V2_MISCITED)}, "draft-v2")
        # 共用一张签单复签：甲全对，乙有一处错引。
        preview = self.catalog.preview(PUBLISHER, {"examples": SHEET})
        self.assertEqual((preview["matched"], preview["total"]), (2, 3))
        self.assertEqual(preview["books"], {"DOC-MAP": {"matched": 2, "total": 2},
                                            "DOC-LAN": {"matched": 0, "total": 1}})
        # 印厂收新版在即，甲先签：新版上线，乙留在旧版。
        signed = self.edit("publish", {"revision": 1, "expected_generation": generation,
                                       "contracts": ["DOC-MAP"], "examples": SHEET}, "sign-maple")
        self.assertEqual(signed["signed"], ["DOC-MAP"])
        self.assertEqual(signed["works"]["DOC-MAP"]["revision"], 2)
        self.assertEqual(signed["works"]["DOC-LAN"]["revision"], 1)
        self.assertEqual((signed["sheet"]["matched"], signed["sheet"]["total"]), (2, 3))
        maple = self.catalog.search(VIEWER, {**PRIMARY, "day": 90})
        self.assertEqual(maple["items"][0]["id"], "DOC-MAP:v2:canada")
        lantern = self.catalog.search(VIEWER, {**PRIMARY, "text": "Lantern Hours", "day": 90})
        self.assertEqual(lantern["items"][0]["id"], "DOC-LAN:v1:canada")
        # 错引未改的书不能签：留在旧版。
        with self.assertRaises(Conflict):
            self.edit("publish", {"revision": 1, "expected_generation": signed["generation"],
                                  "contracts": ["DOC-LAN"], "examples": SHEET}, "sign-lantern-early")
        self.assertEqual(self.catalog.status()["generation"], signed["generation"])
        # 签发中途断开重试：同键读回原结果，换键不重复上线。
        replay = self.edit("publish", {"revision": 1, "expected_generation": generation,
                                       "contracts": ["DOC-MAP"], "examples": SHEET}, "sign-maple")
        self.assertEqual(replay, signed)
        retried = self.edit("publish", {"revision": 1, "expected_generation": signed["generation"],
                                        "contracts": ["DOC-MAP"], "examples": SHEET}, "sign-maple-retry")
        self.assertEqual(retried["generation"], signed["generation"])
        # 核准的勘误送到：乙改正后复签全对，再签乙。
        self.edit("ingest", {"events": [{"id": "DOC-LAN:v2:canada", "sequence": 2,
                                         "record": LANTERN_V2_FIXED}]}, "errata")
        fixed = self.edit("publish", {"revision": 1, "expected_generation": signed["generation"],
                                      "contracts": ["DOC-LAN"], "examples": SHEET}, "sign-lantern")
        self.assertEqual((fixed["sheet"]["matched"], fixed["sheet"]["total"]), (3, 3))
        self.assertEqual(fixed["works"]["DOC-LAN"]["revision"], 2)
        lantern = self.catalog.search(VIEWER, {**PRIMARY, "text": "Lantern Hours", "day": 90})
        self.assertEqual(lantern["items"][0]["id"], "DOC-LAN:v2:canada")
        # 结果能查到各书实际在用的版次；分签核了两次账。
        works = self.catalog.info(PUBLISHER)["current"]["works"]
        self.assertEqual({book: item["revision"] for book, item in works.items()},
                         {"DOC-MAP": 2, "DOC-LAN": 2})
        self.assertEqual(len(self.catalog.info(PUBLISHER)["releases"]), 3)

    def test_shared_batch_signs_both_books_in_one_audit(self):
        generation = self.seed()
        self.edit("ingest", {"events": draft_events(LANTERN_V2_FIXED)}, "draft-v2")
        # 两书同批只核一次账：整张签单一次签发。
        signed = self.edit("publish", {"revision": 1, "expected_generation": generation,
                                       "require_match": True, "examples": SHEET}, "sign-batch")
        self.assertEqual((signed["sheet"]["matched"], signed["sheet"]["total"]), (3, 3))
        self.assertEqual({book: item["revision"] for book, item in signed["works"].items()},
                         {"DOC-MAP": 2, "DOC-LAN": 2})
        self.assertEqual(len(self.catalog.info(PUBLISHER)["releases"]), 2)

    def test_unknown_or_malformed_book_selection_rejected(self):
        generation = self.seed()
        with self.assertRaises(BusinessError):
            self.edit("publish", {"revision": 1, "expected_generation": generation,
                                  "contracts": ["DOC-XYZ"]}, "unknown-book")
        for bad in ([], ["DOC-MAP", "DOC-MAP"], ["not-a-contract"], "DOC-MAP"):
            with self.subTest(contracts=bad), self.assertRaises(BusinessError):
                self.edit("publish", {"revision": 1, "expected_generation": generation,
                                      "contracts": bad}, f"bad-{bad}")
