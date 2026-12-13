import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from compare_previews import render


class PreviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root/"verification.json"
        pair = dict(reference=10, generated=11, exact_matches=9)
        self.raw = dict(stamps=pair, level_units=pair, unassociated_units=pair,
                        scatter=dict(procedural=pair, static_trees=pair),
                        terrain={k: dict(different_samples=2) for k in ("height", "zone", "material")})
        self.ue = dict(same_job=False, instances=pair)
        for i, side in enumerate(("reference", "generated")):
            folder = self.root/(side+" #")/("Mission_"+side)
            folder.mkdir(parents=True)
            self.ue[side] = dict(job=str(folder/"job.json"))
            self.raw[side] = dict(path=str(folder.parent))
            flags = (f"LogInit: Command Line: /Game/Captures/{folder.name}/Scene -ScenePreview "
                     "-ScenePreviewNoFog -ViewX=0 -ViewY=0 -ViewZ=5000 -ViewYaw=0 -ViewPitch=-90 -ViewRoll=0")
            for mode in ("Lit", "Unlit"):
                self.log = folder/("Independent"+mode+"-editor.log")
                self.log.write_text(flags+(" -ScenePreviewUnlit" if mode == "Unlit" else ""))
                self.png = folder/("Independent"+mode+".png")
                Image.new("RGB", (3, 2), (i*12, 0, 0)).save(self.png)

    def page(self):
        self.path.write_text(json.dumps(dict(ue=self.ue, manifest=dict(build=25480438, effective_seed=255),
                                             all_compared_records_exact=False, history=dict(raw=self.raw),
                                             control=dict(raw=self.raw))))
        return render(self.path)

    def test_compared_metrics_and_relative_urls(self):
        page = self.page()
        self.assertIn("4.000 / 255", page)
        self.assertIn("0.00%", page)
        self.assertIn("reference%20%23/Mission_reference/IndependentLit.png", page)
        self.assertIn("0x000000ff", page)
        self.assertIn("9 / 10", page)
        self.assertIn("仍有差异", page)
        self.assertNotIn(str(self.root), page)

    def test_optional_close_pair_has_separate_camera_and_images(self):
        self.assertNotIn("CompareClose.html", self.page())
        with self.assertRaises(FileNotFoundError):
            render(self.path, close=True)
        for side in ("reference", "generated"):
            folder = Path(self.ue[side]["job"]).parent
            for mode in ("Lit", "Unlit"):
                old = folder/("Independent"+mode+"-editor.log")
                (folder/("Close"+mode+"-editor.log")).write_text(old.read_text().replace("ViewZ=5000", "ViewZ=3456"))
                (folder/("Close"+mode+".png")).write_bytes((folder/("Independent"+mode+".png")).read_bytes())
        self.assertIn('href="CompareClose.html"', render(self.path, paired=True))
        page = render(self.path, close=True)
        self.assertIn('href="Compare.html"', page)
        self.assertIn("CloseUnlit.png", page)
        self.assertIn("34.56", page)
        self.assertNotIn("IndependentLit.png", page)

    def test_small_differences_are_not_reported_as_zero(self):
        for side in ("reference", "generated"):
            folder = Path(self.ue[side]["job"]).parent
            for mode in ("Lit", "Unlit"):
                img = Image.new("RGB", (200, 200))
                if side == "generated":
                    img.putpixel((0, 0), (12, 0, 0))
                img.save(folder/("Independent"+mode+".png"))
        page = self.page()
        self.assertIn("0.0001 / 255", page)
        self.assertIn("<b>1</b> 个像素不同", page)
        self.assertNotIn("100.00%", page)

    def test_require_same_pose_and_mode(self):
        flags = self.log.read_text()
        for bad in (flags.replace("ViewZ=5000", "ViewZ=5100"), flags.replace("-ScenePreviewUnlit", ""),
                    flags.replace("ViewX", "Missing"), flags+" -VerticalFOV=40"):
            self.log.write_text(bad)
            with self.assertRaises(ValueError):
                self.page()

    def test_reject_unrelated_previews_and_dimensions(self):
        Image.new("RGB", (2, 3)).save(self.png)
        with self.assertRaisesRegex(ValueError, "dimensions"):
            self.page()
        self.ue["reference"]["job"] = self.ue["generated"]["job"]
        with self.assertRaisesRegex(ValueError, "directories"):
            self.page()
