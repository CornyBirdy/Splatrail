"""Time-left estimate from tool output. Lines use the formats in the tools' source (see core/eta.py)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from splatrail.core import eta  # noqa: E402

G = "I20261208 14:02:11.123456 12345 {}] "  # glog prefix COLMAP puts on LOG(INFO) lines


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class T(unittest.TestCase):
    def setUp(self):
        self.c = Clock()
        self.e = eta.Eta(self.c)

    def test_feature_extraction_eta(self):
        self.e.set_step("Extracting features")
        self.e.feed(G.format("feature_extraction.cc:271") + "Processed file [1/300]")
        self.c.t = 3
        self.e.feed(G.format("feature_extraction.cc:271") + "Processed file [3/300]")
        self.assertIsNone(self.e.step_left())  # too early to say
        self.c.t = 30
        self.e.feed(G.format("feature_extraction.cc:271") + "Processed file [30/300]")
        self.assertAlmostEqual(self.e.step_left(), 30 * 270 / 29)  # 29 images in 30 s, 270 to go
        self.assertEqual(self.e.lines(), ["Elapsed 0:30",
                                          "30/300 images · about 5 min left in this step (rough)"])
        self.assertEqual(self.e.images_total, 300)

    def test_new_step_resets(self):
        self.e.set_step("Extracting features")
        self.e.feed("Processed file [300/300]")
        self.c.t = 100
        self.e.set_step("Matching features")
        self.assertEqual((self.e.done, self.e.total), (0, 0))
        self.assertEqual(self.e.lines()[1], "no progress counter for this step")
        self.e.feed(G.format("pairing.cc:563") + "Processing image [1/300]")
        self.c.t = 110
        self.e.feed(G.format("pairing.cc:563") + "Processing image [21/300]")
        self.assertAlmostEqual(self.e.step_left(), 10 * 279 / 20)

    def test_exhaustive_blocks(self):
        self.e.feed(G.format("pairing.cc:214") + "Processing block [2/3, 1/3]")
        self.assertEqual((self.e.done, self.e.total, self.e.kind), (4, 9, "blocks matched"))
        self.e.feed("Matching block [3/3, 3/3]")  # COLMAP 3.x wording
        self.assertEqual(self.e.done, 9)

    def test_colmap3_matching_and_loop_indexing(self):
        self.e.feed("Matching image [5/90]")
        self.assertEqual((self.e.done, self.e.total), (5, 90))
        self.e.feed("Indexing image [2/90]")  # a different counter: restarts timing
        self.assertEqual((self.e.kind, self.e.done), ("images indexed", 2))

    def test_mapper_registered_images(self):
        self.e.feed("Processed file [200/200]")
        self.e.set_step("Reconstructing (COLMAP incremental)")
        self.e.feed(G.format("incremental_pipeline.cc:620") + "Registering image #17 (num_reg_frames=40)")
        self.assertEqual((self.e.done, self.e.total, self.e.kind), (40, 200, "images registered"))
        self.e.feed("Registering image #18 (41)")  # COLMAP 3.x
        self.assertEqual(self.e.done, 41)

    def test_glomap_phase_only(self):
        self.e.set_step("Reconstructing (GLOMAP, COLMAP global_mapper)")
        self.e.feed(G.format("global_mapper.cc:575") + "Running global positioning")
        self.assertEqual(self.e.lines()[1], "global positioning · no progress counter for this step")

    def test_osvtool_frames(self):
        self.e.set_step("Stitching a.osv with OpenOSV (1/1)")
        self.e.feed("  10/600 frames  21.4 fps  (Vulkan)")
        self.c.t = 20
        self.e.feed("  200/600 frames  25.3 fps  (Vulkan)")
        self.assertEqual(self.e.kind, "frames")
        self.assertAlmostEqual(self.e.step_left(), 20 * 400 / 190)

    def test_unrelated_lines_ignored(self):
        for line in ("> colmap feature_extractor --database_path x", "  Name:            img_0001.jpg",
                     "Elapsed time: 0.012 [minutes]", "frame=  120 fps= 30", "12/34 something else"):
            self.e.feed(line)
        self.assertEqual(self.e.total, 0)

    def test_finish_and_format(self):
        self.c.t = 3725
        self.e.finish()
        self.c.t = 9999
        self.assertEqual(self.e.lines(), ["Took 1:02:05"])
        self.assertEqual(eta.fmt_rough(20), "under a minute")
        self.assertEqual(eta.fmt_rough(150), "about 2 min")
        self.assertEqual(eta.fmt_rough(3600 + 33 * 60), "about 1 h 35 min")
        self.assertEqual(eta.fmt_rough(2 * 3600 + 58 * 60), "about 3 h")



class BrushEta(unittest.TestCase):
    def test_training_steps(self):
        t = [0.0]
        e = eta.Eta(clock=lambda: t[0])
        e.set_step("Training")
        e.feed("Training 30000 steps")
        e.feed("[INFO] Refine iter 200, 1000 splats.")
        t[0] = 100.0
        e.feed("[INFO] Refine iter 3200, 90000 splats.")
        self.assertEqual((e.done, e.total, e.kind), (3200, 30000, "steps"))
        self.assertAlmostEqual(e.step_left(), 100.0 * (30000 - 3200) / 3000)

if __name__ == "__main__":
    unittest.main()
