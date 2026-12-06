"""Window binding safety, thumbnail ownership and local playback lifecycle."""
import ctypes
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock,patch

import small_mirror_windows as windows
import small_mirror_panels as panels


class WindowBindingTests(unittest.TestCase):
    def setUp(self):
        self.u,self.d=MagicMock(),MagicMock()
        self.u.SetWinEventHook.return_value=10
        self.u.IsWindow.return_value=True
        self.u.IsWindowVisible.return_value=True
        self.u.IsIconic.return_value=False
        self.u.GetWindowTextLengthW.return_value=20
        def process(_hwnd,pid):pid._obj.value=100;return 101
        def title(_hwnd,buffer,_size):buffer.value='Test window';return 11
        def kind(_hwnd,buffer,_size):buffer.value='ExampleClass';return 12
        self.u.GetWindowThreadProcessId.side_effect=process
        self.u.GetWindowTextW.side_effect=title
        self.u.GetClassNameW.side_effect=kind
        with patch.object(ctypes,'WinDLL',side_effect=[self.u,self.d]):
            self.api=windows.WindowAPI()
        self.token=self.api.token(99)
        self.mask=MagicMock();self.mask.winfo_id.return_value=200
        self.u.GetAncestor.return_value=201
        self.u.SetWindowPos.return_value=True

    def test_title_change_keeps_binding(self):
        self.u.GetWindowTextW.side_effect=lambda _h,buffer,_s:setattr(buffer,'value','Renamed')
        self.assertTrue(self.api.valid(self.token))

    def test_closed_window_is_unbound(self):
        self.u.IsWindow.return_value=False
        self.assertFalse(self.api.valid(self.token))
        self.assertIsNone(self.api.bounds(self.token))
        self.assertFalse(self.api.cover(self.mask,self.token,(1,2,3,4)))
        self.u.SetWindowPos.assert_not_called()

    def test_same_process_handle_reuse_is_unbound_after_destroy(self):
        self.api.callback(None,0x8001,99,0,0,101,0)
        self.assertFalse(self.api.valid(self.token))
        self.assertEqual(self.api.token(99).epoch,1)

    def test_child_destroy_does_not_unbind_window(self):
        self.api.callback(None,0x8001,99,-4,0,101,0)
        self.assertTrue(self.api.valid(self.token))

    def test_different_process_handle_reuse_is_unbound(self):
        def process(_hwnd,pid):pid._obj.value=200;return 101
        self.u.GetWindowThreadProcessId.side_effect=process
        self.assertFalse(self.api.valid(self.token))

    def test_minimized_and_hidden_sources_have_no_cover_bounds(self):
        self.u.IsIconic.return_value=True
        self.assertIsNone(self.api.bounds(self.token))
        self.u.IsIconic.return_value=False;self.u.IsWindowVisible.return_value=False
        self.assertIsNone(self.api.bounds(self.token))
        self.u.GetWindowRect.assert_not_called()

    def test_source_moves_and_resizes_are_read_live(self):
        def rect(_hwnd,value):
            value._obj.left=-100;value._obj.top=30;value._obj.right=500;value._obj.bottom=430
            return True
        self.u.GetWindowRect.side_effect=rect
        self.assertEqual(self.api.bounds(self.token),(-100,30,600,400))

    def test_adjacent_mask_is_demoted_before_preserving_z_order(self):
        self.u.GetWindowLongPtrW.side_effect=lambda hwnd,_index:8 if hwnd==201 else 0
        self.u.GetWindow.return_value=201
        self.assertTrue(self.api.cover(self.mask,self.token,(10,20,400,300)))
        calls=self.u.SetWindowPos.call_args_list
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[0].args[1].value,ctypes.c_void_p(-2).value)
        self.assertEqual(calls[1].args,(201,None,10,20,400,300,0x210|0x4))

    def test_cover_stays_below_unrelated_foreground_window(self):
        self.u.GetWindowLongPtrW.return_value=0;self.u.GetWindow.return_value=300
        self.assertTrue(self.api.cover(self.mask,self.token,(10,20,400,300)))
        self.u.SetWindowPos.assert_called_once_with(201,300,10,20,400,300,0x210)

    def test_topmost_group_boundary_uses_normal_top_without_referencing_privileged_hwnd(self):
        self.u.GetWindow.return_value=300
        self.u.GetWindowLongPtrW.side_effect=lambda hwnd,_index:8 if hwnd==300 else 0
        self.assertTrue(self.api.cover(self.mask,self.token,(10,20,400,300)))
        self.u.SetWindowPos.assert_called_once_with(201,None,10,20,400,300,0x210)

    def test_stable_cover_has_no_repeated_native_position_or_z_order_writes(self):
        self.u.GetWindowLongPtrW.return_value=0;self.u.GetWindow.return_value=201
        def rect(_hwnd,result):
            value=result._obj;value.left=10;value.top=20;value.right=410;value.bottom=320
            return True
        self.u.GetWindowRect.side_effect=rect
        for _ in range(100):self.assertTrue(self.api.cover(self.mask,self.token,(10,20,400,300)))
        self.u.SetWindowPos.assert_not_called()
        # Actual movement still requires an immediate update.
        self.api.cover(self.mask,self.token,(15,25,400,300))
        self.u.SetWindowPos.assert_called_once_with(201,None,15,25,400,300,0x210|0x4)

    def register(self):
        def register(_destination,_source,result):result._obj.value=555;return 0
        self.d.DwmRegisterThumbnail.side_effect=register
        return self.api.thumbnail(self.mask,self.token)

    def test_thumbnail_checks_binding_before_registration(self):
        self.u.IsWindow.return_value=False
        self.assertIsNone(self.api.thumbnail(self.mask,self.token))
        self.d.DwmRegisterThumbnail.assert_not_called()

    def test_thumbnail_release_and_api_close_are_idempotent(self):
        thumb=self.register()
        self.api.close_thumbnail(thumb);self.api.close_thumbnail(thumb)
        self.api.close();self.api.close()
        self.d.DwmUnregisterThumbnail.assert_called_once_with(thumb)
        self.u.UnhookWinEvent.assert_called_once_with(10)

    def test_api_close_releases_remaining_thumbnail(self):
        self.register();self.api.close()
        self.d.DwmUnregisterThumbnail.assert_called_once_with(555)
        self.assertEqual(self.api.thumbnails,set())




if __name__=='__main__':unittest.main(verbosity=2)
