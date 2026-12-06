"""Privacy-output regression for the original, count-only animation path."""
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from small_mirror_performer import PerformerFrameRenderer


class OriginalPreviewTests(unittest.TestCase):
    def setUp(self):
        self.renderer=PerformerFrameRenderer(Path(__file__).parent/'assets'/'guardian')

    def test_anonymous_status_does_not_claim_camera_is_off(self):
        captured=[]
        original=ImageDraw.ImageDraw.text
        def record(draw,xy,text,*args,**kwargs):
            captured.append(text)
            return original(draw,xy,text,*args,**kwargs)
        with patch.object(ImageDraw.ImageDraw,'text',new=record):
            self.renderer.render_guard((640,480),1)
        self.assertIn('仅提醒 · 未遮挡',captured)
        self.assertNotIn('预览不连接相机',captured)
        self.assertNotIn('效果预览 · 相机未开启',captured)

    def test_guard_has_no_person_slots_or_giant_caption(self):
        picture=self.renderer.render_guard((440,220),1)
        self.assertEqual(picture.size,(440,220))
        self.assertEqual(self.renderer._guard_layout((440,220))['observers'],())

    def test_guard_labels_preview_reminder_and_confirmed_protection_truthfully(self):
        original=ImageDraw.ImageDraw.text
        for protected,preview,expected in ((False,False,'仅提醒 · 未遮挡'),(True,False,'屏幕保护已启动'),
                                           (False,True,'效果预览'),(True,True,'效果预览')):
            captured=[]
            def record(draw,xy,text,*args,**kwargs):
                captured.append(text)
                return original(draw,xy,text,*args,**kwargs)
            with patch.object(ImageDraw.ImageDraw,'text',new=record):
                self.renderer.render_guard((440,220),1,protected=protected,preview=preview)
            self.assertIn(expected,captured)
            if not protected or preview:self.assertNotIn('屏幕保护已启动',captured)
            self.assertFalse(any(text.startswith('入镜 ') or text.startswith('检测到 ') for text in captured))

    def test_small_guard_text_fits_from_minimum_to_high_dpi(self):
        original=ImageDraw.ImageDraw.text
        for size in ((240,160),(280,160),(440,220),(400,340),(440,360),(520,260),(880,440),(1040,520)):
            for protected in (False,True):
                captured=[]
                def record(draw,xy,text,*args,**kwargs):
                    font=kwargs['font'];box=draw.textbbox(xy,text,font=font,anchor=kwargs.get('anchor'))
                    captured.append((text,box,font.size))
                    return original(draw,xy,text,*args,**kwargs)
                with patch.object(ImageDraw.ImageDraw,'text',new=record):
                    for _motion,start,seconds in self.renderer.program.timeline():
                        self.renderer.render_guard(size,start+seconds*.6,protected=protected)
                layout=self.renderer._guard_layout(size)
                for text,(x0,y0,x1,y1),font_size in captured:
                    self.assertTrue(0<=x0<x1<=size[0] and 0<=y0<y1<=size[1],(size,text,(x0,y0,x1,y1)))
                    self.assertGreaterEqual(font_size,11)
                    if text.startswith('本机处理'):
                        self.assertLessEqual(x1,size[0]-layout['margin']-layout['button_reserved'])
                    elif text!='窥贼 · 守护者':
                        self.assertGreaterEqual(x0,layout['copy'][0])
                        self.assertLessEqual(y1,layout['copy'][3])

    def test_partial_or_pending_cover_does_not_claim_success_or_no_cover(self):
        original=ImageDraw.ImageDraw.text
        for protected,preview,expected in ((False,False,'保护未完成'),(True,False,'屏幕保护已启动'),
                                           (False,True,'效果预览'),(True,True,'效果预览')):
            captured=[]
            def record(draw,xy,text,*args,**kwargs):
                captured.append(text)
                return original(draw,xy,text,*args,**kwargs)
            with patch.object(ImageDraw.ImageDraw,'text',new=record):
                self.renderer.render_guard((440,220),1,protected=protected,
                                     preview=preview,protection_pending=True)
            self.assertIn(expected,captured)
            if not protected:
                self.assertNotIn('屏幕保护已启动',captured)
                self.assertNotIn('仅提醒 · 未遮挡',captured)
            if not protected and not preview:self.assertIn('请检查所选窗口。',captured)

    def test_guard_keeps_selected_phrase_styles_effective(self):
        # The local GIF already has a fixed caption; styles apply to imported GIFs.
        self.renderer.configure(['patrol'],['guard'])
        direct=self.renderer.render_guard((440,220),1)
        self.renderer.configure(['patrol'],['absurd'])
        absurd=self.renderer.render_guard((440,220),1)
        self.assertEqual(direct.tobytes(),absurd.tobytes())

    def test_guard_plays_owned_imported_gif_frames(self):
        root=Path(__file__).parent;build=root/'build';build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=build,prefix='guard-owned-gif-') as directory:
            folder=Path(directory)
            shutil.copyfile(root/'assets'/'guardian'/'programs.json',folder/'programs.json')
            frames=[Image.new('RGB',(48,48),color) for color in ('red','blue')]
            frames[0].save(folder/'patrol.gif',save_all=True,append_images=frames[1:],duration=100,loop=0)
            renderer=PerformerFrameRenderer(folder,['patrol'],['guard'])
            first=renderer.render_guard((440,220),0)
            second=renderer.render_guard((440,220),.15)
            self.assertNotEqual(first.tobytes(),second.tobytes())

    def test_original_actor_programmes_have_distinct_motion_without_media(self):
        patrol=self.renderer._standby_actor((240,240),1,'patrol')
        salute=self.renderer._standby_actor((240,240),1,'salute')
        shield=self.renderer._standby_actor((240,240),1,'combo')
        self.assertNotEqual(patrol.tobytes(),salute.tobytes())
        self.assertNotEqual(salute.tobytes(),shield.tobytes())

    def test_private_preview_covers_six_poses_and_original_fallback_still_works(self):
        from small_mirror_performer import PREVIEW_POSES,preview_actor_path
        self.assertEqual(len(self.renderer._preview_poses),6 if preview_actor_path().is_file() else 0)
        self.assertEqual(set(PREVIEW_POSES.values()),set(range(6)))
        with patch('small_mirror_performer._load_preview_actor',return_value=()), patch('small_mirror_performer.preview_gif_dir',return_value=Path(__file__).parent/'missing-private-assets'):
            fallback=PerformerFrameRenderer(Path(__file__).parent/'assets'/'guardian')
        with patch.object(fallback,'_standby_actor',wraps=fallback._standby_actor) as original:
            picture=fallback.render_guard((400,340),0)
        self.assertEqual(picture.size,(400,340))
        original.assert_called_once()

    def test_guard_character_is_centred_and_clear_of_small_copy(self):
        for size in ((280,280),(400,340),(440,360),(880,720)):
            layout=self.renderer._guard_layout(size)
            left,top,right,bottom=layout['actor']
            self.assertLessEqual(abs((left+right)/2-size[0]/2),1)
            self.assertLess(bottom,layout['copy'][1])
            self.assertGreaterEqual(top,layout['top'])


if __name__=='__main__':
    unittest.main()
