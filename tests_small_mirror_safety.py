"""False-trigger and multi-view regressions; synthetic pixels, no camera/profile."""
import unittest
from unittest.mock import MagicMock,patch
import numpy as np
import tests_small_mirror_integration as integration
from small_mirror_attention import ObserverGroup
from small_mirror_protection import ProtectionPolicy


class SafetyTests(unittest.TestCase):
    setUpClass=classmethod(integration.Tests.setUpClass.__func__)
    tearDownClass=classmethod(integration.Tests.tearDownClass.__func__)
    make_app=integration.Tests.make_app
    observer_packet=integration.Tests.observer_packet
    enrollment_app=integration.Tests.enrollment_app

    def test_explicit_headphone_supplement_preserves_original_and_cancels_safely(self):
        app=self.enrollment_app();app.owner_supplement=True
        app.owner_samples=[np.ones(128,dtype=np.float32) for _ in range(12)]
        original=app.owner_samples
        app.finish_enrollment()
        self.assertIs(app.owner_samples,original)
        self.assertEqual(len(app.pending_owner_samples),24)
        for old,new in zip(original,app.pending_owner_samples[:12]):np.testing.assert_array_equal(old,new)
        app.owner_store.save.assert_not_called()
        app.cancel_enrollment()
        self.assertIs(app.owner_samples,original)
        app.owner_store.save.assert_not_called()

    def test_unmatched_batch_or_single_outlier_cannot_pollute_owner_gallery(self):
        for matching in (0,3):
            app=self.enrollment_app();app.owner_supplement=True
            original=app.owner_samples
            positive=np.ones(128,dtype=np.float32)
            negative=-positive
            packet=app.current_packet()
            packet.enrollment_samples=[positive.copy() for _ in range(matching)]+[negative.copy() for _ in range(12-matching)]
            app.finish_enrollment()
            self.assertIs(app.owner_samples,original)
            self.assertIsNone(getattr(app,'pending_owner_samples',None))
            self.assertFalse(app.owner_verifying)
            app.owner_store.save.assert_not_called()

    def protect_app(self):
        app=self.make_app();app.rois=[(0,0,1,1)];app.sensitive.set(True)
        app.has_protection=lambda:True;app.show_mask=MagicMock()
        return app

    def test_empty_owner_uncertain_and_unconfirmed_faces_never_start_actions(self):
        for role,confirmed in (('owner',True),('uncertain',True),('other',False)):
            app=self.protect_app()
            for serial,now in enumerate((0,.4,.8,1.2,2),1):
                packet=self.observer_packet(serial,now)
                packet.faces[0].update(identity=role,face_confirmed=confirmed)
                self.assertFalse(app.observe_packet(packet,now))
                app.process_protection(packet,now)
            app.show_mask.assert_not_called();self.assertEqual(app.stats.total,0)
        app=self.protect_app()
        for serial,now in enumerate((0,.5,1,2,3),1):
            packet=self.observer_packet(serial,now,present=False)
            app.process_protection(packet,now)
        app.show_mask.assert_not_called()

    def test_bad_or_old_input_cannot_uncover_an_existing_auto_cover(self):
        for kind in ('uncertain','unconfirmed','stale'):
            app=self.protect_app();app.mask_active=app.auto_mask=True
            app.restore=MagicMock()
            for serial,now in enumerate((0,.5,1,2,3),1):
                packet=self.observer_packet(serial,now)
                if kind=='uncertain':packet.faces[0]['identity']='uncertain'
                elif kind=='unconfirmed':packet.faces[0]['face_confirmed']=False
                else:packet.timestamp=now-1
                app.process_protection(packet,now)
            app.restore.assert_not_called()

    def test_away_observer_plus_an_unresolved_person_does_not_reveal_content(self):
        for confirmed in (True,False):
            app=self.protect_app();app.mask_active=app.auto_mask=True
            app.attention_required.set(True);app.restore=MagicMock()
            for serial,now in enumerate((0,1,2.1,3),1):
                packet=self.observer_packet(serial,now)
                packet.faces[0]['row'][8]=134
                unknown=dict(packet.faces[0],bbox=(180,40,40,40),track_id=2,
                             identity='uncertain' if confirmed else 'other',face_confirmed=confirmed)
                packet.faces.append(unknown)
                app.process_protection(packet,now)
            app.restore.assert_not_called()

    def test_stale_or_future_packets_cannot_start_a_new_cover(self):
        for offset in (-.81,.2):
            app=self.protect_app()
            for serial,now in enumerate((2,2.4,2.8,3.2),1):
                packet=self.observer_packet(serial,now+offset)
                app.process_protection(packet,now)
                self.assertFalse(app.observe_packet(packet,now))
            app.show_mask.assert_not_called()

    def test_different_tracks_cannot_pool_cover_or_facing_evidence(self):
        app=self.protect_app();app.attention_required.set(True)
        app.session_gate=app.new_session_gate()
        for serial,now in enumerate((0,.4,.8,1.2,1.6,2),1):
            packet=self.observer_packet(serial,now,target=serial)
            self.assertFalse(app.observe_packet(packet,now))
            app.process_protection(packet,now)
        app.show_mask.assert_not_called();self.assertEqual(app.stats.total,0)

    def test_multiple_people_confirm_individually_and_keep_four_seats(self):
        self.core.load_dependencies()
        app=self.protect_app();app.attention_required.set(True);app.session_gate=app.new_session_gate()
        def packet(serial,now,ids):
            result=self.observer_packet(serial,now)
            result.faces=[]
            for key in ids:
                item=self.observer_packet(serial,now,target=key).faces[0]
                item=dict(item);x=10+key*48
                item['bbox']=(x,40,40,40);item['row']=item['row'].copy()
                item['row'][0]=x;item['row'][4:14:2]+=x-100
                result.faces.append(item)
            result.face=result.faces[0]['bbox'] if result.faces else None
            return result
        for serial,now in enumerate((0,.5,1.01),1):
            p=packet(serial,now,[1,2]);app.observe_packet(p,now)
        self.assertEqual([i['track_id'] for i in app.observer_slots],[1,2])
        for serial,now in enumerate((1.1,1.6,2.11),4):
            p=packet(serial,now,[5,4,3,2,1]);app.observe_packet(p,now)
        self.assertEqual([i['track_id'] for i in app.observer_slots][:2],[1,2])
        self.assertEqual(len(app.observer_slots),4)
        p=packet(7,2.2,[2,3,4,5]);app.observe_packet(p,2.2)
        self.assertIsNone(app.observer_slots[0])
        self.assertEqual(app.observer_slots[1]['track_id'],2)
        self.assertEqual(app.stats.total,1)

    def test_decision_evidence_uses_its_actual_pixels_after_point_three_seconds(self):
        app=self.protect_app();packet=self.observer_packet(7,10)
        newer=np.full_like(packet.frame,210)
        app.worker.preview_latest=lambda:(90,10.5,newer)
        with patch.object(self.app.time,'monotonic',return_value=10.5):
            preview=app.live_preview_packet(packet)
        self.assertIs(preview.frame,packet.frame)
        self.assertIs(preview.faces,packet.faces)
        self.assertFalse(preview.identity_ready)
        self.assertEqual(app.observation_candidates(preview), [])


class GroupAndPolicyTests(unittest.TestCase):
    def test_three_early_hits_cannot_finish_attention_on_a_repeated_frame(self):
        from small_mirror_attention import FacingTimer
        from tests_small_mirror_v7 import face
        timer=FacingTimer()
        for serial,now in ((1,0),(2,.2),(3,.4),(3,1.0)):
            self.assertFalse(timer.update(now,serial,face()))
        self.assertTrue(timer.update(1.01,4,face()))

    def test_missing_seat_clears_pixels_and_replaces_only_after_grace(self):
        group=ObserverGroup()
        first=[{'track_id':i} for i in (1,2,3,4,5)]
        slots=group.update(0,1,first,False)
        self.assertEqual([x['track_id'] for x in slots],[1,2,3,4])
        slots=group.update(.1,2,first[1:],False)
        self.assertIsNone(slots[0]);self.assertEqual(slots[1]['track_id'],2)
        slots=group.update(.6,3,first[1:],False)
        self.assertEqual([x['track_id'] for x in slots],[5,2,3,4])

    def test_explicit_empty_target_set_cannot_acquire(self):
        policy=ProtectionPolicy()
        for serial,now in enumerate((0,.5,1,1.5,2),1):
            self.assertIsNone(policy.update(now,serial,True,False,True,targets=()))


if __name__=='__main__':unittest.main()
