"""Session output gates and unchanged protection; no real camera or user data."""
import json
import queue
import time
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import tkinter as tk
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
import small_mirror as mirror


class PrivacyOptionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        mirror.core.load_dependencies()
        cls.build=Path(__file__).resolve().parent/'build'
        cls.build.mkdir(exist_ok=True)

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=self.build,prefix='privacy-options-')
        self.profile=Path(self.temp.name)
        (self.profile/'settings.json').write_text(json.dumps({
            'record_enabled':True,'live_faces_enabled':True,
            'camera_notice_accepted':True,'live_faces_confirmed':True,
            'recording_confirmed':True}),encoding='utf-8')
        self.root=tk.Tk()
        self.app=mirror.PrivacyApp(self.root,self.profile,enable_shell=False)
        self.root.after_cancel(self.app.tick_after);self.app.tick_after=None
        self.root.update_idletasks()

    def tearDown(self):
        self.app.worker=None
        self.app.close()
        self.temp.cleanup()

    def test_restart_ignores_old_enabled_flags_and_never_saves_session_permission(self):
        app=self.app
        self.assertFalse(app.camera_notice_accepted)
        app.camera_notice_accepted=True
        self.assertTrue(app.save_config())
        settings=json.loads(app.config_path.read_text(encoding='utf-8'))
        self.assertTrue(all(key not in settings for key in
                            ('camera_notice_accepted','live_faces_confirmed','recording_confirmed','live_faces_enabled','record_enabled')))

    def test_camera_decline_starts_neither_camera_nor_enrollment(self):
        app=self.app
        with patch.object(mirror.messagebox,'askyesno',return_value=False), \
             patch.object(mirror.core,'CameraWorker') as worker:
            app.start_protection()
        worker.assert_not_called()
        self.assertTrue(app.paused)
        self.assertIsNone(app.owner_window)
        self.assertFalse(app.camera_notice_accepted)

    def test_camera_can_start_after_notice_without_exposing_main_preview(self):
        app=self.app;app.owner_samples=[np.ones(128,dtype=np.float32)]
        worker=SimpleNamespace(stop_event=threading.Event(),configure=MagicMock(),start=MagicMock(),
                               is_alive=lambda:True,stop=MagicMock())
        with patch.object(mirror.messagebox,'askyesno',return_value=True) as notice, \
             patch.object(mirror.core,'CameraWorker',return_value=worker):
            app.start_protection()
        notice.assert_called_once()
        worker.start.assert_called_once()
        self.assertTrue(app.camera_notice_accepted)
        self.assertFalse(app.preview_enabled.get())
        self.assertFalse(app.paused)

    def test_mirror_off_does_not_suppress_automatic_cover(self):
        app=self.app;app.paused=False;app.rois=[(0,0,1,1)]
        app.owner_samples=[np.ones(128,dtype=np.float32)]
        app.attention_required.set(False);app.sensitive.set(True)
        app.has_protection=MagicMock(return_value=True);app.show_mask=MagicMock()
        for serial,now in ((1,0.),(2,.17),(3,.34)):
            packet=mirror.core.FacePacket(frame=np.zeros((200,200,3),dtype=np.uint8),
                ready=True,identity_ready=True,serial=serial,timestamp=now,
                faces=[dict(bbox=(40,40,50,70),track_id=7,identity='other',
                            face_confirmed=True,detection_accepted=True)])
            app.process_protection(packet,now)
        app.show_mask.assert_called_once_with(automatic=True)

    def test_owner_persistence_is_explicit_choice(self):
        self.app.open_owner_settings()
        self.assertFalse(self.app.remember_owner.get())
        self.assertIsNone(self.app.worker)

    def test_recording_module_and_runtime_entries_are_absent_even_with_legacy_settings(self):
        self.assertFalse((Path(mirror.__file__).parent/'small_mirror_recording.py').exists())
        for name in ('recorder','record_enabled','recording_allowed','recording_changed','process_recording','open_recordings'):
            self.assertFalse(hasattr(self.app,name),name)
        self.assertNotIn('record_enabled',self.app.config)
        self.assertFalse((self.profile/'recordings').exists())

    def test_usage_guide_is_reachable_and_reusable_without_camera(self):
        app=self.app
        with patch.object(mirror.core,'CameraWorker') as camera:
            app.open_preferences('使用说明')
            self.assertEqual(app.preferences_tabs.index(app.preferences_tabs.select()),4)
            previous=app.preferences_window
            app.open_preferences('动画')
            self.assertIs(app.preferences_window,previous)
            self.assertEqual(app.preferences_tabs.index(app.preferences_tabs.select()),3)
            app.close_preferences();app.open_preferences('使用说明')
            camera.assert_not_called()

    def test_local_gif_import_preview_and_delete_keep_original_file(self):
        app=self.app;app.open_preferences('动画')
        folder=self.profile/'owned-original';folder.mkdir()
        source=folder/'patrol.gif'
        mirror.core.Image.new('RGB',(24,24),'#C1D8AB').save(source,format='GIF')
        original=source.read_bytes()
        with patch.object(mirror.filedialog,'askdirectory',return_value=str(folder)),patch.object(mirror.messagebox,'askyesno',return_value=True):
            app.import_local_media()
        deadline=time.monotonic()+8
        while app.media_task is not None and time.monotonic()<deadline:
            self.root.update();time.sleep(.02)
        self.assertIsNone(app.media_task)
        self.assertNotEqual(app.active_media_dir,mirror.performer_asset_dir())
        self.assertTrue(app.performer_renderer.wait_for_assets(5))
        app.preview_performer();self.root.update()
        self.assertTrue(app.bar_shown);self.assertIsNotNone(app.bar_image)
        self.assertIsNone(app.worker)
        with patch.object(mirror.messagebox,'askyesno',return_value=True):app.remove_local_media()
        self.assertEqual(app.active_media_dir,mirror.performer_asset_dir())
        self.assertEqual(source.read_bytes(),original)

    def test_failed_import_is_visible_and_keeps_current_media(self):
        app=self.app;app.open_preferences('动画');before=app.active_media_dir
        app.media_task=queue.SimpleQueue();app.media_task.put((False,'没有可用的 GIF'))
        with patch.object(mirror.messagebox,'showerror') as error:app.poll_media_import()
        error.assert_called_once();self.assertEqual(error.call_args.kwargs['parent'],app.preferences_window)
        self.assertEqual(app.active_media_dir,before)

    def test_delete_during_import_does_not_race_with_background_write(self):
        app=self.app;app.media_task=queue.SimpleQueue()
        with patch.object(mirror.messagebox,'askyesno') as confirm,patch.object(mirror,'clear_packs') as clear:
            app.remove_local_media()
        clear.assert_not_called();confirm.assert_not_called()
        app.media_task=None

    def test_auto_cover_defaults_wait_for_a_target_and_restore_saved_fixed_targets_without_camera(self):
        app=self.app
        self.assertTrue(app.auto_cover_preference)
        self.assertFalse(app.sensitive.get())
        self.assertFalse(app.protection_confirmed())
        app.protect_regions=[[20,20,100,80]]
        with patch.object(mirror.core,'desktop_bounds',return_value=(0,0,1920,1080,1920,1080)):
            app.sync_auto_cover_choice();self.assertTrue(app.sensitive.get())
            self.assertTrue(app.save_config());app.close()
            self.root=tk.Tk();self.app=mirror.PrivacyApp(self.root,self.profile,enable_shell=False)
            self.root.after_cancel(self.app.tick_after);self.app.tick_after=None
            self.root.update_idletasks();self.root.update()
        self.assertTrue(self.app.auto_cover_preference and self.app.sensitive.get())
        self.assertTrue(self.app.paused);self.assertIsNone(self.app.worker)

    def test_manual_auto_cover_off_survives_target_changes_and_restart(self):
        app=self.app;app.protect_regions=[[20,20,100,80]]
        app.sync_auto_cover_choice();self.assertTrue(app.sensitive.get())
        app.sensitive.set(False);app.sensitive_changed()
        self.assertFalse(app.auto_cover_preference)
        app.set_protected_windows([SimpleNamespace(hwnd=1,pid=2,epoch=0,title='Synthetic')])
        self.assertFalse(app.sensitive.get())
        app.clear_protect_regions();self.assertFalse(app.sensitive.get())
        app.protect_regions=[[20,20,100,80]];app.sync_auto_cover_choice()
        self.assertFalse(app.sensitive.get());app.save_config();app.close()
        self.root=tk.Tk();self.app=mirror.PrivacyApp(self.root,self.profile,enable_shell=False)
        self.root.after_cancel(self.app.tick_after);self.app.tick_after=None
        self.root.update_idletasks();self.root.update()
        self.assertFalse(self.app.auto_cover_preference or self.app.sensitive.get())

    def test_settings_cannot_restore_personal_display(self):
        app = self.app
        app.open_preferences('显示')
        self.assertEqual(app.preferences_tabs.index(app.preferences_tabs.select()), 0)
        for name in ('mirror_toggle', 'live_faces_enabled', 'mirror_style_picker', 'mirror_effects_picker'):
            self.assertFalse(hasattr(app, name))
        self.assertNotIn('live_faces_enabled', app.config)
        with self.assertRaises(TypeError):
            app.show_bar(packet=mirror.core.FacePacket(frame=np.ones((8, 8, 3), dtype=np.uint8)))

    def test_guard_preview_has_a_real_button_and_closes_without_camera(self):
        app=self.app;app.preview_performer();self.root.update()
        self.assertEqual(app.bar_size(),(400,340))
        self.assertFalse(app.bar_click_through())
        self.assertTrue(app.guard_restore_button.winfo_ismapped())
        self.assertGreaterEqual(app.guard_restore_button.winfo_height(),app.guard_restore_button.winfo_reqheight())
        self.assertEqual(app.guard_restore_button.cget('text'),'结束预览')
        app.guard_restore_button.invoke();self.root.update()
        self.assertFalse(app.bar_shown or app.demo_bar)
        self.assertIsNone(app.worker);self.assertEqual(app.stats.total,0)

    def test_guard_restore_button_restores_content_and_defers_repeat(self):
        app=self.app;app.protect_regions=[[40,40,300,180]]
        app.show_mask();self.assertTrue(app.protection_confirmed())
        app.show_bar()
        self.root.update()
        self.assertEqual(app.guard_restore_button.cget('text'),'恢复内容')
        app.guard_restore_button.invoke();self.root.update()
        self.assertFalse(app.mask_active or app.bar_shown)
        self.assertGreater(app.guard_snooze_until,time.monotonic())
        self.assertGreater(app.protection_policy().remaining(time.monotonic()),0)

    def test_uncovered_guard_dismissal_does_not_pause_automatic_protection(self):
        app=self.app
        app.show_bar()
        self.root.update()
        self.assertEqual(app.guard_restore_button.cget('text'),'收起提醒')
        app.guard_restore_button.invoke()
        self.assertFalse(app.bar_shown)
        self.assertGreater(app.guard_snooze_until,time.monotonic())
        self.assertEqual(app.protection_policy().remaining(time.monotonic()),0)


if __name__=='__main__':unittest.main()
