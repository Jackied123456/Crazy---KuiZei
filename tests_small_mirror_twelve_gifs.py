"""Exercise the installed 12-clip guardian in the no-mirror rendering path."""
import hashlib
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import ImageDraw
from small_mirror_performer import CLIP_FILES, PerformerFrameRenderer


class TwelveGifTests(unittest.TestCase):
    def test_builtin_clips_render_and_advance_without_repeated_caption(self):
        root=Path(__file__).parent
        renderer=PerformerFrameRenderer(root/'assets'/'guardian')
        self.assertTrue(renderer.wait_for_assets())
        self.assertEqual(set(renderer._clips),set(CLIP_FILES))
        self.assertEqual(len(renderer.program.steps),12)
        hashes=[]
        seen=[]
        for _program,_style,step,start in renderer.program.steps:
            clip=renderer._clips[step['clip']]
            self.assertEqual(step['duration_ms'],1680)
            self.assertEqual(clip.duration_ms,1680)
            self.assertTrue(clip.has_caption)
            self.assertEqual(len(clip.frames),14)
            seen.append(renderer.program.state(start/1000+.15).clip)
            first=renderer.render_guard((560,440),start/1000+.15,preview=True)
            second=renderer.render_guard((560,440),start/1000+.75,preview=True)
            self.assertNotEqual(hashlib.sha256(first.tobytes()).digest(),hashlib.sha256(second.tobytes()).digest())
            hashes.append(hashlib.sha256(second.tobytes()).digest())
        self.assertEqual(len(set(seen)),12)
        self.assertEqual(len(set(hashes)),12)
        captured=[]
        original=ImageDraw.ImageDraw.text
        def capture(draw,xy,text,*args,**kwargs):
            captured.append(text)
            return original(draw,xy,text,*args,**kwargs)
        with patch.object(ImageDraw.ImageDraw,'text',new=capture):
            renderer.render_guard((560,440),.5,preview=True)
        self.assertNotIn(renderer.program.state(.5).phrase,captured)


if __name__=='__main__':
    unittest.main()
