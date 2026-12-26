import json
from pathlib import Path
import tempfile
import unittest

from mosaic_reference import read_recipe, rectangles
from qc_gate import digest


class MosaicReferenceTests(unittest.TestCase):
    def test_frame_rectangles_require_local_area_and_exact_frame_number(self):
        self.assertEqual(rectangles({"2": [20, 30, 110, 140]}, 3, 640, 360),
                         {2: [[20, 30, 110, 140]]})
        for rows in ({"3": [20, 30, 110, 140]}, {"02": [20, 30, 110, 140]},
                     {"2": [0, 0, 640, 360]}, {"2": [0, 0, 650, 150]}):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                rectangles(rows, 3, 640, 360)

    def test_recipe_requires_bound_edl_and_flagged_shot(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            edl, recipe = root/"edl.json", root/"recipe.json"
            edl.write_text("[]", encoding="utf-8")
            recipe.write_text(json.dumps(dict(schema_version=1, edl_sha256=digest(edl),
                                             prepack=[], postpack={"1": [20, 30, 110, 140]})), encoding="utf-8")
            spec = dict(edl=edl.name, size=[1920, 1080],
                        mosaic_reference=dict(path=recipe.name, sha256=digest(recipe)))
            marked = [(0, 3, {"id": "s", "content_risk": True})]
            self.assertEqual(read_recipe(spec, root, marked, 3)[1], {1: [[20, 30, 110, 140]]})
            with self.assertRaisesRegex(ValueError, "人工审看"):
                read_recipe(spec, root, [(0, 3, {"id": "s"})], 3)
            edl.write_text("[{}]", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "EDL"):
                read_recipe(spec, root, marked, 3)
            recipe.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "身份"):
                read_recipe(spec, root, marked, 3)
