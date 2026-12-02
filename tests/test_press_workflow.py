import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from folioimpose.imposition import Stock, Stocks
from folioimpose.job import Job
from folioimpose.manuscript import Page
from folioimpose.output import export_job, preflight
from folioimpose.proofs import fingerprint

SAMPLES = Path(__file__).resolve().parent.parent / "samples"


def page_material(name):
    return Page.read(json.loads((SAMPLES / name).read_text(encoding="utf-8")))


def sheet_pages(sheet, side):
    return tuple(p.slot.number if p.slot.page else None for p in getattr(sheet, side))


class PressWorkflow(unittest.TestCase):
    def setUp(self):
        self.job = Job.read(SAMPLES / "field-notes.json")

    def sign_all(self):
        return [self.job.sign(n, f"Proofreader {n}") for n in (1, 2)]

    def test_booklet_side_assignments_and_tail_padding(self):
        outer, inner = self.job.layout[0].sheets
        expected = ((8, 1), (2, 7), (6, 3), (4, 5))
        actual = tuple(sheet_pages(sheet, side) for sheet in (outer, inner) for side in ("front", "back"))
        self.assertEqual(actual, expected)
        tail_outer, tail_inner = self.job.layout[1].sheets
        self.assertEqual(sheet_pages(tail_outer, "front"), (None, 9))
        self.assertEqual(sheet_pages(tail_outer, "back"), (10, None))
        self.assertEqual(sheet_pages(tail_inner, "front"), (None, 11))
        self.assertEqual(sheet_pages(tail_inner, "back"), (None, None))
        self.assertEqual([s.binding for s in self.job.layout[1].slots], list(range(1, 9)))

    def test_alternate_device_turn_rotates_only_back_side(self):
        self.sign_all()
        self.job.configure(Stocks.uniform(Stock("Mill B", 425, 301, 12, "short")), 8)
        outer = self.job.layout[0].sheets[0]
        self.assertEqual(sheet_pages(outer, "front"), (8, 1))
        self.assertEqual(sheet_pages(outer, "back"), (7, 2))
        self.assertEqual([p.rotation for p in (*outer.front, *outer.back)], [0, 0, 180, 180])
        self.assertEqual(len(preflight(self.job)), 2)

    def test_mixed_stocks_keep_reading_order_with_per_sheet_geometry(self):
        cover = Stock("Cover Board", 450, 320, 15, "long")
        body = Stock("Text Web", 425, 301, 12, "short")
        self.job.configure(Stocks(cover, body), 8)
        outer, inner = self.job.layout[0].sheets
        self.assertEqual((outer.stock, inner.stock), (cover, body))
        expected = ((8, 1), (2, 7), (6, 3), (5, 4))
        actual = tuple(sheet_pages(sheet, side) for sheet in (outer, inner) for side in ("front", "back"))
        self.assertEqual(actual, expected)
        self.assertEqual([p.rotation for p in (*inner.front, *inner.back)], [0, 0, 180, 180])
        self.assertEqual([s.binding for s in self.job.layout[0].slots], list(range(1, 9)))
        self.assertEqual(outer.front[1].trim.x, 262.5)
        self.assertEqual(inner.front[1].trim.x, 245.25)

    def test_substitution_preserves_placement_and_requires_fresh_signature(self):
        prior = self.sign_all()
        replacement = page_material("tide-window-r2.json")
        original = self.job.pages[2]
        self.job.replace_page("p03", replacement)
        inner_right = self.job.layout[0].sheets[1].front[1]
        self.assertEqual((inner_right.slot.number, inner_right.slot.page), (3, replacement))
        self.assertIsNone(self.job.approval_for(self.job.layout[0]))
        self.assertEqual(self.job.approval_for(self.job.layout[1]), prior[1])
        self.assertEqual(prior[0].signature.slots[2].page, original)
        self.job.replace_page("p03", original)
        self.assertEqual(fingerprint(self.job.layout[0]), prior[0].digest)
        self.assertIsNone(self.job.approval_for(self.job.layout[0]))
        self.assertEqual([finding.signature for finding in preflight(self.job)], [1])

    def test_body_stock_change_invalidates_signature_but_history_keeps_both_stocks(self):
        cover = Stock("Cover Board", 450, 320, 15, "long")
        body = Stock("Text Web", 425, 301, 12, "long")
        self.job.configure(Stocks(cover, body), 8)
        self.sign_all()
        self.job.configure(Stocks(cover, Stock("Text Web Recycled", 425, 301, 18, "long")), 8)
        self.assertEqual(self.job.stocks.cover, cover)
        for signature in self.job.layout:
            self.assertIsNone(self.job.approval_for(signature))
        self.assertEqual([finding.signature for finding in preflight(self.job)], [1, 2])
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "signed proof"):
                export_job(self.job, Path(folder) / "press.zip")
        archived = self.job.history[0].signature
        self.assertEqual(archived.stocks, Stocks(cover, body))
        self.assertEqual(archived.sheets[0].stock, cover)
        self.assertEqual(archived.sheets[1].stock, body)
        self.sign_all()
        self.assertEqual(len(preflight(self.job)), 0)

    def test_tighter_body_margin_blocks_inner_sheet_despite_fitting_cover(self):
        cover = Stock("Cover Board", 425, 301, 12, "long")
        body = Stock("Text Web", 425, 301, 60, "long")
        self.job.configure(Stocks(cover, body), 8)
        issues = [issue for issue in preflight(self.job) if "trim exceeds" in issue.message]
        self.assertEqual(len(issues), 5)
        self.assertEqual(len([issue for issue in issues if issue.signature == 1]), 4)
        for issue in issues:
            self.assertIn("Sheet 2", issue.message)
            self.assertIn("body stock Text Web", issue.message)
        with self.assertRaisesRegex(ValueError, "trim"):
            self.job.sign(1, "Proofreader")
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "body stock Text Web"):
                export_job(self.job, Path(folder) / "press.zip")

    def test_export_feeds_each_sheet_on_its_own_stock_in_signature_order(self):
        cover = Stock("Cover Board", 450, 320, 15, "long")
        body = Stock("Text Web", 425, 301, 12, "long")
        self.job.configure(Stocks(cover, body), 8)
        self.sign_all()
        with tempfile.TemporaryDirectory() as folder:
            target = export_job(self.job, Path(folder) / "press.zip")
            with ZipFile(target) as archive:
                layout = json.loads(archive.read("manifest.json"))
                ps = archive.read("imposed.ps").decode("ascii")
        sheets = layout["signatures"][0]["sheets"]
        self.assertEqual([sheet["role"] for sheet in sheets], ["cover", "body"])
        self.assertEqual([sheet["stock"]["name"] for sheet in sheets], ["Cover Board", "Text Web"])
        self.assertEqual(layout["signatures"][0]["stocks"]["body"]["name"], "Text Web")
        points = 72 / 25.4
        cover_size = f"/PageSize [{450 * points:.6f} {320 * points:.6f}]"
        body_size = f"/PageSize [{425 * points:.6f} {301 * points:.6f}]"
        self.assertEqual(ps.count(cover_size), 4)
        self.assertEqual(ps.count(body_size), 4)
        order = [ps.index(f"%%Page: S1-{sheet}-{side}") for sheet in (1, 2) for side in ("front", "back")]
        self.assertEqual(order, sorted(order))

    def test_oversize_page_blocks_sign_and_export_without_overwriting(self):
        self.sign_all()
        self.job.replace_page("p03", page_material("wide-tide-map-r3.json"))
        self.assertTrue(any("Sheet 2 front right" in issue.message for issue in preflight(self.job)))
        with self.assertRaisesRegex(ValueError, "trim"):
            self.job.sign(1, "Proofreader")
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "press.zip"
            target.write_bytes(b"previous package")
            with self.assertRaisesRegex(ValueError, "page 3"):
                export_job(self.job, target)
            self.assertEqual(target.read_bytes(), b"previous package")

    def test_release_contains_signed_sides_with_artwork_and_dimensions(self):
        self.sign_all()
        with tempfile.TemporaryDirectory() as folder:
            target = export_job(self.job, Path(folder) / "press.zip")
            with ZipFile(target) as archive:
                self.assertEqual(archive.namelist(), ["imposed.ps", "manifest.json"])
                layout = json.loads(archive.read("manifest.json"))
                ps = archive.read("imposed.ps").decode("ascii")
        rows = layout["signatures"]
        self.assertEqual(layout["format"], 2)
        self.assertEqual([s["signed_by"] for s in rows], ["Proofreader 1", "Proofreader 2"])
        self.assertEqual([sheet["role"] for sheet in rows[0]["sheets"]], ["cover", "body"])
        self.assertEqual([sheet["stock"]["name"] for sheet in rows[0]["sheets"]], ["Cover Board", "Mill 425"])
        page = rows[0]["sheets"][1]["front"][1]
        self.assertEqual(page["trim"], {"x": 245.25, "y": 50.5, "width": 135, "height": 200})
        self.assertIn("%%Pages: 8", ps)
        self.assertIn("%%Page: S1-2-front 3\n", ps)
        self.assertIn("245.25 50.5 translate", ps)
        self.assertIn("(Tide Window) show", ps)

    def test_existing_v1_history_has_active_and_superseded_proofs(self):
        job = Job.read(SAMPLES / "field-notes-v1-proof-history.json")
        self.assertEqual(job.pages[2].revision, "r2")
        self.assertEqual(job.stocks, Stocks.uniform(Stock("Mill 425", 425, 301, 12, "long")))
        self.assertEqual(job.history[0].signature.slots[2].page.revision, "r1")
        archived = job.history[0].signature
        self.assertEqual([sheet.stock.name for sheet in archived.sheets], ["Mill 425", "Mill 425"])
        self.assertIsNone(job.approval_for(job.layout[0]))
        self.assertEqual(job.approval_for(job.layout[1]).signer, "Ivo Proof")
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "saved.json"
            job.save(target)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["format"], 2)
            self.assertEqual(Job.read(target).record(), job.record())
