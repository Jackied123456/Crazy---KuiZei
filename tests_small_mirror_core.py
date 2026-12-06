"""Bounded local core checks; never opens a camera or uses the network."""

import argparse
import math
import os
import unittest
from unittest import mock

import small_mirror_core as core


def face_row(x,y,w,h,score=.9):
    return [x,y,w,h,x+.30*w,y+.35*h,x+.70*w,y+.35*h,
            x+.50*w,y+.55*h,x+.35*w,y+.78*h,x+.65*w,y+.78*h,score]


class GeometryTests(unittest.TestCase):
    def test_exclusions_override_detection_areas_and_choose_observer(self):
        rows = [face_row(40,30,40,40,.99),face_row(140,30,20,20,.85)]
        excluded = [(0, 0, .5, 1)]
        result = core._interpret_faces(rows, 200, 100, [(0, 0, 1, 1)], exclusions=excluded)
        self.assertEqual(result.face, (140, 30, 20, 20))
        self.assertTrue(result.faces[0]['excluded'])
        self.assertFalse(result.faces[0]['accepted'])
        self.assertTrue(result.faces[1]['accepted'])
        self.assertIsNone(core._interpret_faces(rows[:1], 200, 100, [(0, 0, 1, 1)],
                                               exclusions=excluded).face)

    def test_exclusions_include_center_or_substantial_overlap_and_multiple_zones(self):
        face = (40, 40, 20, 20)
        self.assertTrue(core.excluded_face(face, 100, 100, [(.4,.4,.6,.6)]))
        self.assertTrue(core.excluded_face(face, 100, 100, [(0,0,.45,1)]))
        self.assertFalse(core.excluded_face(face, 100, 100, [(0,0,.41,1)]))
        self.assertTrue(core.excluded_face(face, 100, 100, [(0,0,.1,.1),(.4,.4,.6,.6)]))

    def test_head_crop_redacts_owner_pixels_without_modifying_original(self):
        import numpy as np
        frame = np.full((100,100,3), 255, dtype=np.uint8)
        crop = core.redact_exclusions(frame, (20,20,80,80), [(0,0,.3,1),(.7,.7,1,1)])
        self.assertEqual(crop.shape, (60,60,3))
        self.assertTrue(np.all(crop[:, :10] == 0))
        self.assertTrue(np.all(crop[50:,50:] == 0))
        self.assertTrue(np.all(crop[10:40,10:40] == 255))
        self.assertTrue(np.all(frame == 255))

    def test_normalize_legacy_multiple_and_invalid(self):
        self.assertEqual(core.normalize_rois((.2, .1, .8, .9)), [(.2, .1, .8, .9)])
        self.assertEqual(core.normalize_rois([(.8, .9, .2, .1), (.2, .1, .8, .9)]), [(.2, .1, .8, .9)])
        self.assertEqual(core.normalize_rois([(-1, 0, .3, 2), (0, 0, 0, 1), (math.nan, 0, 1, 1)]),
                         [(0.0, 0.0, .3, 1.0)])
        self.assertEqual(core.normalize_rois(None), [])

    def test_multiregion_owner_exclusion_and_overlap_single_match(self):
        rois = [(0, 0, .3, 1), (.7, 0, 1, 1)]
        self.assertIsNone(core.matching_region((40, 30, 20, 20), 100, 100, rois))
        self.assertEqual(core.matching_region((4, 20, 20, 20), 100, 100, rois), 0)
        self.assertEqual(core.matching_region((74, 20, 20, 20), 100, 100, rois), 1)
        self.assertEqual(core.matching_region((20, 20, 20, 20), 100, 100,
                                             [(0, 0, .6, 1), (.1, 0, .7, 1)]), 0)

    def test_center_and_majority_required(self):
        self.assertIsNone(core.matching_region((5, 5, 80, 80), 100, 100, [(.4, .4, .6, .6)]))
        self.assertIsNone(core.matching_region((10, 20, 20, 20), 100, 100, [(0, 0, .2, 1)]))
        self.assertEqual(core.matching_region((15, 20, 20, 20), 100, 100, [(0, 0, .3, 1)]), 0)

    def test_head_expansion_bounded_to_matched_roi(self):
        roi = (.2, .1, .8, .9)
        self.assertEqual(core.observer_crop((40, 40, 20, 20), 100, 100, roi), (34, 28, 66, 64))
        near_border = core.observer_crop((22, 12, 20, 20), 100, 100, roi)
        self.assertEqual(near_border, (20, 10, 48, 36))
        self.assertIsNone(core.observer_crop((2, 2, 10, 10), 100, 100, roi))
        eye = core.observer_crop((40, 40, 20, 20), 100, 100, roi, eye_mode=True)
        self.assertTrue(20 <= eye[0] < eye[2] <= 80 and 10 <= eye[1] < eye[3] <= 90)

    def test_confidence_size_and_scale(self):
        rows = [face_row(20,20,20,20,.60)]
        high = core._interpret_faces(rows, 200, 200, [(0, 0, 1, 1)], "高", 2, 2)
        standard = core._interpret_faces(rows, 200, 200, [(0, 0, 1, 1)], "标准", 2, 2)
        self.assertEqual(high.face, (40, 40, 40, 40))
        self.assertIsNone(standard.face)
        self.assertFalse(standard.faces[0]["accepted"])
        rows = [face_row(10,10,11,11,.99)]
        self.assertIsNone(core._interpret_faces(rows, 100, 100, [(0, 0, 1, 1)]).face)
        rows = [face_row(10,10,12,12,.99)]
        self.assertIsNotNone(core._interpret_faces(rows, 100, 100, [(0, 0, 1, 1)]).face)

    def test_configure_and_stop_do_not_open_camera(self):
        worker = core.CameraWorker(0)
        worker.configure([(.1, .1, .4, .9), (.6, .1, .9, .9)], resolution="1920x1080")
        self.assertEqual(worker.resolution, "1920×1080")
        self.assertEqual(len(worker.rois), 2)
        worker.stop()
        self.assertTrue(worker.stop_event.is_set())
        self.assertIsNone(worker.latest().frame)

    def test_landmark_geometry_rejects_texture_candidates_but_allows_roll(self):
        good=face_row(20,20,80,100)
        self.assertTrue(core.face_landmark_quality(good)[0])
        self.assertFalse(core.face_landmark_quality([20,20,80,100]+[0]*10+[.99])[0])
        for position,value in ((4,math.nan),(8,160),(9,21),(12,good[10]),(13,good[11])):
            invalid=good.copy();invalid[position]=value
            if position in (12,13):
                invalid[12:14]=invalid[10:12]
            self.assertFalse(core.face_landmark_quality(invalid)[0])
        # Rotate the complete landmark constellation without changing its
        # proportions. Roll is valid geometry, unlike collinear ghost points.
        angle=.35;c,s=math.cos(angle),math.sin(angle)
        rolled=good.copy()
        for index in range(4,14,2):
            px,py=good[index]-60,good[index+1]-70
            rolled[index],rolled[index+1]=60+c*px-s*py,70+s*px+c*py
        self.assertTrue(core.face_landmark_quality(rolled)[0])

    def test_suspected_face_retains_preview_evidence_without_trigger_permission(self):
        malformed=[20,20,80,100]+[0]*10+[.99]
        result=core._interpret_faces([malformed],200,200,[(0,0,1,1)])
        item=result.faces[0]
        self.assertTrue(item['detection_accepted'])
        self.assertFalse(item['face_confirmed']);self.assertFalse(item['accepted'])
        self.assertTrue(item['face_quality_reason']);self.assertIsNone(result.face)
        item['identity']='other'
        core.classify_faces(result,[(0,0,1,1)],True)
        self.assertFalse(item['protection_candidate']);self.assertIsNone(result.face)

    def test_uncertain_identity_cannot_start_protection_even_with_confirmed_face(self):
        faces=[]
        for i,role in enumerate(('owner','uncertain','other')):
            item=core._interpret_faces([face_row(20+i*50,20,30,40)],200,100,[(0,0,1,1)]).faces[0]
            item['identity']=role;faces.append(item)
        result=core.classify_faces(core.DetectionResult(faces=faces),[(0,0,1,1)],True)
        self.assertEqual([item['protection_candidate'] for item in faces],[False,False,True])
        self.assertEqual(result.face,faces[-1]['bbox'])
        self.assertNotIn('先保护',faces[1]['reason'])

    def test_duplicate_merge_uses_landmarks_to_preserve_adjacent_real_heads(self):
        first=face_row(40,20,80,100,.9)
        adjacent=face_row(75,20,80,100,.85)
        self.assertGreater(core._row_overlap(first,adjacent)[0],.30)
        self.assertEqual(len(core.YuNetDetector.merge_rows([first,adjacent])),2)
        duplicate=face_row(41,21,80,100,.95)
        self.assertEqual(len(core.YuNetDetector.merge_rows([first,duplicate])),1)
        nested=first.copy();nested[:4]=[0,-40,160,200];nested[-1]=.8
        self.assertLess(core._row_overlap(first,nested)[0],.30)
        self.assertTrue(core.same_face_rows(first,nested))
        self.assertEqual(len(core.YuNetDetector.merge_rows([first,nested])),1)


class FaceConfirmationTests(unittest.TestCase):
    def setUp(self):
        import numpy as np
        if core.cv2 is None:core.load_dependencies()
        self.frame=np.zeros((300,400,3),dtype=np.uint8)
        self.rois=[(0,0,1,1)]

    def detector(self,outputs):
        detector=core.YuNetDetector.__new__(core.YuNetDetector)
        detector.detector=mock.Mock()
        detector.detector.detect.side_effect=[(None,rows) for rows in outputs]
        detector.zoom_cursor=0;detector.focus_tile=None;detector.focus_seen=-1e9
        return detector

    def test_strong_native_face_keeps_fast_path(self):
        detector=self.detector([[face_row(100,80,40,50,.95)]])
        with mock.patch.object(detector,'zoom_tiles',return_value=[]),mock.patch.object(detector,'confirm_candidate') as review:
            result=detector.detect(self.frame,self.rois)
        self.assertTrue(result.faces[0]['face_confirmed']);review.assert_not_called()
        self.assertEqual(result.faces[0]['detection_source'],'frame')

    def test_weak_or_tiny_native_face_requires_successful_context_recheck(self):
        for row in (face_row(100,80,40,50,.60),face_row(100,80,20,25,.95)):
            for passed in (False,True):
                detector=self.detector([[row]])
                with mock.patch.object(detector,'zoom_tiles',return_value=[]),mock.patch.object(detector,'confirm_candidate',return_value=passed) as review:
                    result=detector.detect(self.frame,self.rois)
                review.assert_called_once()
                self.assertEqual(result.faces[0]['face_confirmed'],passed)
                self.assertEqual(result.face is not None,passed)

    def test_zoom_only_small_face_is_retained_after_recheck(self):
        # A 400x300 search tile is enlarged 2x. Native 20x25 remains eligible,
        # without requiring the full-frame pass to have detected that face.
        detector=self.detector([None,[face_row(200,160,40,50,.95)]])
        with mock.patch.object(detector,'zoom_tiles',return_value=[(0,0,400,300)]),mock.patch.object(detector,'confirm_candidate',return_value=True) as review:
            result=detector.detect(self.frame,self.rois)
        self.assertEqual(result.face,(100,80,20,25));review.assert_called_once()
        self.assertEqual(result.faces[0]['detection_source'],'tile')

    def test_context_recheck_requires_same_location_and_valid_landmarks(self):
        candidate=core._interpret_faces([face_row(100,80,20,25,.65)],400,300,self.rois).faces[0]
        # Review crop bounds are (62,44,158,141), resized threefold.
        review_row=face_row(114,108,60,75,.95)
        for row,expected in ((review_row,True),(face_row(12,12,60,75,.95),False),
                             ([114,108,60,75]+[0]*10+[.99],False),
                             (face_row(114,108,60,75,.6),False)):
            detector=self.detector([[row]])
            self.assertEqual(detector.confirm_candidate(self.frame,candidate,'高'),expected)
        self.assertFalse(self.frame.any())

    def test_recheck_budget_is_bounded_and_failure_is_not_positive_evidence(self):
        rows=[face_row(10+i*45,20,25,30,.65) for i in range(7)]
        detector=self.detector([rows])
        with mock.patch.object(detector,'zoom_tiles',return_value=[]),mock.patch.object(detector,'confirm_candidate',side_effect=RuntimeError('review unavailable')) as review:
            result=detector.detect(self.frame,self.rois)
        self.assertEqual(review.call_count,core.MAX_FACE_RECHECKS)
        self.assertIsNone(result.face)
        self.assertTrue(all(not item['face_confirmed'] for item in result.faces))


def real_model_checks(sample_path=None):
    core.load_dependencies()
    cv2 = core.cv2
    import numpy as np
    with mock.patch.object(cv2, "VideoCapture", side_effect=AssertionError("Camera access forbidden in tests")):
        detector = core.YuNetDetector()
        blank = np.zeros((720, 1280, 3), dtype=np.uint8)
        assert detector.detect(blank, [(0, 0, 1, 1)]).face is None
        if sample_path is None:
            print("REAL MODEL: blank-frame inference passed; no local sample provided.")
            return
        image = cv2.imread(os.fspath(sample_path))
        assert image is not None, "Cannot read the supplied local test sample"
        height, width = image.shape[:2]
        detected = detector.detect(image, [(0, 0, 1, 1)])
        assert detected.face is not None, "YuNet did not detect the official local face sample"
        x, y, w, h = detected.face
        assert 0 <= x < x + w <= width and 0 <= y < y + h <= height
        # The exact same complete image is evaluated; only ROI eligibility changes.
        excluded = detector.detect(image, [(0, 0, .1, .1)])
        assert excluded.face is None
        overlapping = detector.detect(image, [(0, 0, 1, 1), (.1, .1, .95, .95)])
        assert len([face for face in overlapping.faces if face["accepted"]]) == len(
            [face for face in detected.faces if face["accepted"]])
        own = detector.detect(image, [(0, 0, 1, 1)], exclusions=[(0, 0, 1, 1)])
        assert own.face is None and all(not face['accepted'] for face in own.faces)
        # Embed the known portrait at smaller sizes in a wide, uncropped frame.
        successes = []
        for sample_width in (192, 128):
            scaled = cv2.resize(image, (sample_width, round(height * sample_width / width)))
            canvas = np.zeros((720, 1280, 3), dtype=np.uint8)
            sh, sw = scaled.shape[:2]
            canvas[40:40 + sh, 900:900 + sw] = scaled
            small = detector.detect(canvas, [(.65, 0, 1, .6)])
            successes.append((sample_width, small.face is not None,
                              round(max((face["confidence"] for face in small.faces), default=0), 3)))
        assert any(item[1] for item in successes), "No smaller embedded sample was detected"
        print(f"REAL MODEL PASS: official sample, ROI exclusion, overlap count, small-face cases {successes}; no camera.")


def fake_capture_check():
    """Check actual-size retention and property requests without a camera driver."""
    import numpy as np
    core.load_dependencies()
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    worker = core.CameraWorker(0)
    worker.configure([(.6, 0, 1, 1)], resolution="1920×1080")
    snapshots = []

    class FakeCapture:
        def __init__(self):
            self.properties = []
            self.reads = 0
            self.released = False

        def isOpened(self):
            return True

        def set(self, prop, value):
            self.properties.append((prop, value))
            return prop != core.cv2.CAP_PROP_ZOOM

        def get(self, prop):
            return 0.0

        def read(self):
            self.reads += 1
            if self.reads == 1:
                return True, frame
            import time
            deadline=time.monotonic()+3
            while not worker.latest().ready and time.monotonic()<deadline:time.sleep(.005)
            snapshots.append(worker.latest())
            worker.stop()
            return False, None

        def release(self):
            self.released = True

    class FakeDetector:
        def detect(self, original, rois, sensitivity, exclusions):
            assert original is frame and original.shape == (1080, 1920, 3)
            assert rois == [(.6, 0.0, 1.0, 1.0)]
            return core.DetectionResult()

    fake = FakeCapture()
    with mock.patch.object(core.cv2, "VideoCapture", return_value=fake), mock.patch.object(
            core, "YuNetDetector", return_value=FakeDetector()):
        worker.run()
    assert fake.released and len(snapshots) == 1
    packet = snapshots[0]
    assert packet.ready and packet.frame is frame
    assert "实际 1920×1080" in packet.capture_info and "软件无裁切" in packet.capture_info
    assert "变焦 0 请求未接受/未支持" in packet.capture_info
    assert (core.cv2.CAP_PROP_FRAME_WIDTH, 1920) in fake.properties
    assert (core.cv2.CAP_PROP_FRAME_HEIGHT, 1080) in fake.properties
    assert (core.cv2.CAP_PROP_FPS, 15) in fake.properties
    assert (core.cv2.CAP_PROP_ZOOM, 0) in fake.properties
    print("FAKE CAPTURE PASS: original 1920×1080 frame retained, requests reported and driver released; no camera.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample-path")
    args = parser.parse_args()
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(case)
                               for case in (GeometryTests,FaceConfirmationTests))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)
    real_model_checks(args.sample_path)
    fake_capture_check()
