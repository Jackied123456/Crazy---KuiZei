"""Behavior checks using synthetic faces and encrypted local JPEG frames only."""
from pathlib import Path
import tempfile
import shutil
import uuid
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from small_mirror_attention import face_pose, facing_screen
from small_mirror_identity import Enrollment
from small_mirror_effects import EFFECTS, deform


def face(yaw=0., pitch=.5, track=7, person=0):
    vector=np.zeros(128,dtype=np.float32);vector[person]=1
    return dict(track_id=track, test_feature=vector,
                row=np.array([0,0,100,120,30,30,70,30,50+40*yaw,30+40*pitch,
                              35,70,65,70,.99],dtype=np.float32))


class Recognizer:
    def enrollment_feature(self,frame,item):
        return item.get('test_feature'),'没看清你的脸，再试试'


class AttentionTests(unittest.TestCase):
    def test_front_and_small_offsets_pass_but_sideways_and_vertical_offsets_do_not(self):
        for yaw,pitch in ((0,.5),(.18,.45),(-.18,.7)):
            self.assertTrue(facing_screen(face(yaw,pitch)))
        for yaw,pitch in ((.35,.5),(-.35,.5),(0,.15),(0,.95)):
            self.assertFalse(facing_screen(face(yaw,pitch)))

    def test_degenerate_or_missing_landmarks_never_claim_facing(self):
        for row in (None,[],np.zeros(15),[float('nan')]*15):
            self.assertFalse(facing_screen({'row':row}))
        self.assertFalse(facing_screen(None))

    def test_pose_is_invariant_under_camera_resolution_and_translation(self):
        original=face(.16,.62)['row'];scaled=original.copy()
        scaled[:14]*=2
        scaled[4:14:2]+=137;scaled[5:14:2]+=92
        np.testing.assert_allclose(face_pose(original),face_pose(scaled),rtol=1e-6)


class AutomaticEnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.session=Enrollment(Recognizer(),7,automatic=True);self.now=0.

    def add(self,item,count=1):
        for _ in range(count):
            self.session.update(None,[item],self.now);self.now+=.35

    def test_all_four_poses_advance_automatically_and_finish_at_twelve_samples(self):
        for stage,item in enumerate((face(),face(.18),face(-.18),face(0,.62))):
            self.add(item,3)
            self.assertEqual(self.session.stage,stage+1)
        self.assertEqual(len(self.session.samples),12)
        self.assertTrue(self.session.status()['done'])
        self.add(face(),5)
        self.assertEqual(len(self.session.samples),12)

    def test_remaining_front_facing_does_not_silently_complete_the_wizard(self):
        self.add(face(),20)
        self.assertEqual(self.session.stage,1)
        self.assertEqual(len(self.session.samples),3)
        self.assertIn('左',self.session.status()['message'])

    def test_turns_use_individual_front_baseline(self):
        self.add(face(.15,.6),3)
        self.add(face(.20,.6),4)
        self.assertEqual(len(self.session.samples),3)
        self.add(face(.30,.6),3)
        self.assertEqual(self.session.stage,2)
        self.add(face(.02,.6),3)
        self.add(face(.15,.70),3)
        self.assertTrue(self.session.status()['done'])

    def test_lost_track_or_different_face_cannot_add_samples(self):
        self.add(face(),3)
        self.add(face(.18,track=8),3)
        self.assertIn('没跟上',self.session.message)
        self.add(face(.18,person=1),3)
        self.assertIn('不像',self.session.message)
        self.assertEqual(len(self.session.samples),3)

    def test_retry_only_discards_current_partial_pose(self):
        self.add(face(),3);self.add(face(.18),2)
        self.session.retry()
        self.assertEqual(len(self.session.samples),3)
        self.assertEqual(self.session.stage,1)
        self.add(face(.18),3)
        self.assertEqual(self.session.stage,2)

    def test_retry_front_discards_old_baseline_and_quality_failures_do_not_capture(self):
        self.add(face(.15),2);self.session.retry()
        bad=face();bad['test_feature']=None;self.add(bad,3)
        self.assertEqual(self.session.samples,[])
        self.add(face(-.10),3)
        np.testing.assert_allclose(self.session.baseline,(-.10,.5),atol=1e-6)

    def test_sample_vectors_are_copies_not_live_references(self):
        item=face();self.add(item)
        item['test_feature'][:]=0
        self.assertEqual(self.session.samples[0][0],1)

    def test_manual_last_capture_is_opt_in_and_still_checks_quality_and_identity(self):
        self.session.manual_last_capture()
        self.assertFalse(self.session.manual_last_pose)
        for item in (face(),face(.18),face(-.18)):
            self.add(item,3)
        self.add(face(),4)
        self.assertEqual(self.session.stage,3)
        self.assertEqual(len(self.session.samples),9)
        self.session.manual_last_capture()
        bad=face();bad['test_feature']=None
        self.add(bad,2)
        self.assertEqual(len(self.session.samples),9)
        self.add(face(person=1),2)
        self.assertEqual(len(self.session.samples),9)
        self.add(face(),2)
        self.assertFalse(self.session.status()['done'])
        self.add(face())
        self.assertTrue(self.session.status()['done'])
        self.assertEqual(len(self.session.samples),12)
        self.assertFalse(self.session.manual_last_pose)

    def test_retry_clears_manual_last_capture(self):
        for item in (face(),face(.18),face(-.18)):
            self.add(item,3)
        self.session.manual_last_capture()
        self.add(face(),1)
        self.session.retry()
        self.add(face(),4)
        self.assertEqual(len(self.session.samples),9)
        self.assertFalse(self.session.manual_last_pose)


class EffectsTests(unittest.TestCase):
    def test_all_effects_leave_source_camera_pixels_unchanged(self):
        original=np.random.default_rng(7).integers(0,256,(120,160,3),dtype=np.uint8)
        baseline=original.copy()
        for effect in EFFECTS:
            result=deform(original,effect,cv2)
            self.assertEqual(result.shape,original.shape)
            self.assertEqual(result.dtype,original.dtype)
            np.testing.assert_array_equal(original,baseline)
            self.assertFalse(np.shares_memory(result,original))




if __name__=='__main__':unittest.main(verbosity=2)
