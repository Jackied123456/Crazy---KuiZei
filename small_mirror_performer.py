"""Local GIF programme compositor. It neither opens a camera nor hides content."""
from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict
from dataclasses import dataclass
import json
import math
from pathlib import Path
import threading

from PIL import Image, ImageDraw, ImageFont, ImageOps

BG = '#1B2420'
PANEL = '#243029'
TEXT = '#ECF1E9'
MUTED = '#B4C3B7'
ACCENT = '#C1D8AB'
BORDER = '#3C4E40'
SOFT = '#2D3B31'

MOTIONS = (
    ('patrol', '后方巡逻', None, 'guard'),
    ('judge', '暂停营业', None, 'guard'),
    ('punch', '礼貌广播', None, 'guard'),
    ('combo', '保护小连招', None, 'guard'),
    ('barrage', '屏幕休息站', None, 'guard'),
    ('encore', '友好收尾', None, 'guard'),
)
PHRASES = (
    ('cheeky', '轻松一点', '台词', ('轻轻提醒',)),
    ('guard', '屏幕哨兵', '台词', ('直接提醒',)),
    ('absurd', '抽象一点', '台词', ('节目效果',)),
)
DEFAULT_MOTIONS = [row[0] for row in MOTIONS]
DEFAULT_PHRASES = ['guard']
CLIP_FILES = {
    'patrol': 'patrol.gif', 'warning': 'close-warning.gif',
    'earlaugh': 'ear-laugh.gif', 'arms': 'arms-chin.gif',
    'frown': 'frown.gif', 'salute': 'salute-sleep.gif',
    'megaphone': 'megaphone.gif', 'straight': 'black-straight.gif',
    'heart': 'tiny-heart.gif', 'combo': 'tank-combo.gif',
    'barrage': 'red-barrage.gif', 'laugh': 'covered-giggle.gif',
}
MAX_GIF_BYTES=20*1024*1024
MAX_GIF_PIXELS=2_000_000
MAX_GIF_FRAMES=300
MAX_LIBRARY_PIXELS=96_000_000
MAX_OBSERVERS=4
PREVIEW_ACTOR_FILE='optional-actor-preview.png'
PREVIEW_POSES={'patrol':1,'warning':1,'earlaugh':5,'arms':0,'frown':3,'salute':1,
               'megaphone':1,'straight':2,'heart':5,'combo':1,'barrage':3,'laugh':4}


def preview_actor_path():
    return Path(__file__).resolve().parent/'assets'/'local-preview'/PREVIEW_ACTOR_FILE


def preview_gif_dir():
    return Path(__file__).resolve().parent/'assets'/'local-preview'


def _load_preview_actor():
    """Read the approved static atlas only, never any camera or user-profile image.

    The public source manifest omits this optional, local-preview character file.
    Without it, the existing original sentry remains available.
    """
    path=preview_actor_path()
    try:
        if path.is_symlink() or path.stat().st_size>5*1024*1024:return ()
        with Image.open(path) as source:
            if source.format!='PNG' or source.size!=(1536,1024):return ()
            atlas=source.convert('RGB')
        # These rectangles omit the approved contact sheet's white gutters.
        columns=((3,506),(517,1020),(1031,1533))
        rows=((3,499),(510,1021))
        return tuple(atlas.crop((left,top,right,bottom))
                     for top,bottom in rows for left,right in columns)
    except (OSError,ValueError,Image.DecompressionBombError):
        return ()


def normalize_choices(values, valid_ids, defaults):
    """Accept known IDs once, preserving their chosen order; reject strings."""
    valid = set(valid_ids)
    result = []
    if isinstance(values, (list, tuple)):
        for value in values:
            if isinstance(value, str) and value in valid and value not in result:
                result.append(value)
    return result or [value for value in defaults if value in valid]


@dataclass(frozen=True)
class ProgrammeState:
    program: str
    clip: str
    label: str
    phrase: str
    style: str
    local_ms: float
    step_ms: float
    step_index: int
    duration_ms: int


class Programme:
    """An elapsed-time schedule, independent of render rate or camera rate."""
    def __init__(self, definitions, motions, phrases):
        self.definitions = definitions
        self.motions = motions
        self.phrases = phrases
        self.steps = []
        self.ends = []
        self._timeline = []
        total = 0
        for number, motion in enumerate(motions):
            start = total
            style = phrases[number % len(phrases)]
            for step in definitions[motion]['steps']:
                duration = max(20, int(step['duration_ms']))
                self.steps.append((motion, style, dict(step), total))
                total += duration
                self.ends.append(total)
            self._timeline.append((motion, start / 1000, (total - start) / 1000))
        if not self.steps:
            raise ValueError('至少需要一个可用节目。')
        self.duration_ms = total
        self.duration = total / 1000

    def timeline(self):
        return iter(self._timeline)

    def state(self, elapsed):
        try:
            seconds = float(elapsed)
        except (TypeError, ValueError):
            seconds = 0
        if not math.isfinite(seconds):
            seconds = 0
        tick = max(0, seconds) * 1000 % self.duration_ms
        # A tiny tolerance avoids a binary-float value just before an exact cut.
        index = bisect_right(self.ends, tick + 1e-7)
        index = min(index, len(self.steps) - 1)
        motion, style, step, start = self.steps[index]
        local = max(0, tick - start)
        return ProgrammeState(
            motion, step['clip'], step['label'], step['copies'][style], style,
            local + int(step.get('start_ms', 0)), local, index,
            int(step['duration_ms']),
        )


class _Clip:
    """Decode once, retaining every original frame and its actual duration."""
    def __init__(self, path):
        if Path(path).is_symlink() or Path(path).stat().st_size>MAX_GIF_BYTES:
            raise ValueError('Local GIF is linked or too large')
        # Some imported clips contain their own speech bubbles.
        self.has_caption = Path(path).parent.resolve() == preview_gif_dir().resolve()
        self.frames = []
        self.ends = []
        total = 0
        with Image.open(path) as source:
            if source.format!='GIF' or source.n_frames>MAX_GIF_FRAMES or source.width*source.height>MAX_GIF_PIXELS:
                raise ValueError('Local GIF exceeds playback limits')
            for frame_index in range(source.n_frames):
                source.seek(frame_index)
                if source.width*source.height>MAX_GIF_PIXELS:raise ValueError('GIF frame exceeds playback limits')
                duration = max(20, int(source.info.get('duration', 100)))
                picture = source.convert('RGB')
                picture.thumbnail((384, 384), Image.Resampling.LANCZOS)
                # GIFs already use 256 colours. A private palette keeps decoded
                # memory bounded without dropping short gesture frames.
                picture = picture.quantize(colors=256, method=Image.Quantize.FASTOCTREE)
                self.frames.append(picture)
                total += duration
                self.ends.append(total)
        self.duration_ms = total

    def index_at(self, tick):
        # A scheduled segment can intentionally hold the GIF's final frame.
        return min(bisect_right(self.ends, max(0, tick)), len(self.frames) - 1)


def builtin_asset_dir():
    # In a frozen build __file__ is inside the extracted application bundle.
    return Path(__file__).resolve().parent/'assets'/'guardian'


class _ClipLibrary:
    """Decode only static actor assets; never receives a camera frame or a Tk object."""
    def __init__(self, asset_dir, background=False):
        self.clips={}
        self.missing=[]
        self.ready=threading.Event()
        def decode():
            pixels=0
            try:
                for clip,filename in CLIP_FILES.items():
                    locations=[Path(asset_dir)/filename]
                    local_preview=preview_gif_dir()/filename
                    if local_preview not in locations:locations.append(local_preview)
                    fallback=builtin_asset_dir()/filename
                    if fallback not in locations:locations.append(fallback)
                    for path in locations:
                        try:
                            # An incomplete/broken user pack can fall back to
                            # this edition's embedded clip before the sentry.
                            decoded=_Clip(path)
                            count=sum(frame.width*frame.height for frame in decoded.frames)
                            if pixels+count>MAX_LIBRARY_PIXELS:raise ValueError('Local animation pack exceeds playback limits')
                            self.clips[clip]=decoded;pixels+=count
                            break
                        except (OSError,ValueError,EOFError,Image.DecompressionBombError):
                            continue
                    if clip not in self.clips:self.missing.append(filename)
            finally:
                self.ready.set()
        if background:
            threading.Thread(target=decode,name='LocalActorAssets',daemon=True).start()
        else:
            decode()


_LOCAL_LIBRARIES={}


def forget_media_libraries(parent):
    for key in list(_LOCAL_LIBRARIES):
        if Path(key).is_relative_to(Path(parent).resolve()):
            _LOCAL_LIBRARIES.pop(key,None)


class PerformerFrameRenderer:
    """Draw a performer and a fresh observer crop, never storing observer data."""
    def __init__(self, asset_dir, motions=None, phrases=None, background=False):
        self.asset_dir = Path(asset_dir)
        if background:
            key=str(self.asset_dir.resolve())
            if key not in _LOCAL_LIBRARIES:
                _LOCAL_LIBRARIES[key]=_ClipLibrary(self.asset_dir,background=True)
            self._library=_LOCAL_LIBRARIES[key]
            while len(_LOCAL_LIBRARIES)>4:
                oldest=next(iter(_LOCAL_LIBRARIES))
                if oldest==key:break
                _LOCAL_LIBRARIES.pop(oldest)
        else:
            self._library=_ClipLibrary(self.asset_dir)
        self.missing_assets = self._library.missing
        self._clips = self._library.clips
        self._scaled = OrderedDict()
        self._scaled_bytes = 0
        self.cache_limit_bytes = 32 * 1024 * 1024
        self._warmed = set()
        self._fonts = {}
        self._preview_poses = _load_preview_actor()
        manifest = self.asset_dir / 'programs.json'
        self.definitions = json.loads(manifest.read_text(encoding='utf-8-sig'))
        self.configure(motions, phrases)
        # Fill the small programme's first-clip cache before animation begins.
        first = self.program.state(0)
        self._warm_clip(first.clip, self._guard_layout((400, 340))['actor_size'])

    def wait_for_assets(self, timeout=10):
        """For command-line verification only; UI callers never wait for decoding."""
        return self._library.ready.wait(timeout)

    def media_status(self):
        count=len(self._clips);total=len(CLIP_FILES)
        if not self._library.ready.is_set():return f'本地动画：正在准备 {count}/{total}'
        if count==total:return f'本地动画：{count}/{total} 已加载'
        fallback='本地角色预览' if self._preview_poses else '原创哨兵'
        if not count:return fallback+' · 可导入 GIF'
        return f'本地动图 {count}/{total} · {fallback}补位'

    def configure(self, motions=None, phrases=None):
        self.motions = normalize_choices(motions, [row[0] for row in MOTIONS], DEFAULT_MOTIONS)
        self.phrases = normalize_choices(phrases, [row[0] for row in PHRASES], DEFAULT_PHRASES)
        self.program = Programme(self.definitions, self.motions, self.phrases)

    def _font(self, size, bold=False):
        size = max(8, int(size))
        key = (size, bold)
        if key not in self._fonts:
            candidates = (
                Path('C:/Windows/Fonts/msyhbd.ttc' if bold else 'C:/Windows/Fonts/msyh.ttc'),
                Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),
            )
            for candidate in candidates:
                if candidate.is_file():
                    self._fonts[key] = ImageFont.truetype(str(candidate), size)
                    break
            else:
                self._fonts[key] = ImageFont.load_default()
        return self._fonts[key]

    def _cache(self, key, value):
        old = self._scaled.pop(key, None)
        if old is not None:
            self._scaled_bytes -= old.width * old.height * 3
        self._scaled[key] = value
        self._scaled_bytes += value.width * value.height * 3
        while self._scaled_bytes > self.cache_limit_bytes and len(self._scaled) > 1:
            _, evicted = self._scaled.popitem(last=False)
            self._scaled_bytes -= evicted.width * evicted.height * 3

    def _scaled_frame(self, clip_id, index, size):
        key = (clip_id, index, tuple(size))
        cached = self._scaled.get(key)
        if cached is not None:
            self._scaled.move_to_end(key)
            return cached
        frame = self._clips[clip_id].frames[index].convert('RGB')
        frame = ImageOps.contain(frame, size, Image.Resampling.BILINEAR)
        self._cache(key, frame)
        return frame

    def _warm_clip(self, clip_id, size):
        key = (clip_id, tuple(size))
        if clip_id not in self._clips or key in self._warmed:
            return
        self._warmed.add(key)
        # Bound metadata too, when the floating window is resized frequently.
        if len(self._warmed) > 60:
            self._warmed = {key}
        # Scale the remaining frames on demand. Scaling a whole 91-frame clip
        # at a scene boundary caused a visible pause, particularly after resize.
        self._scaled_frame(clip_id, 0, size)

    def _round_image(self, target, picture, box, radius, background=SOFT):
        x0,y0,x1,y1 = box
        image = Image.new('RGB', (x1-x0, y1-y0), background)
        image.paste(picture, ((image.width-picture.width)//2, (image.height-picture.height)//2))
        mask = Image.new('L', image.size)
        ImageDraw.Draw(mask).rounded_rectangle((0,0,image.width-1,image.height-1), radius, fill=255)
        target.paste(image, (x0,y0), mask)

    @staticmethod
    def _actor_canvas(picture, size):
        canvas = Image.new('RGB',size,SOFT)
        canvas.paste(picture,((size[0]-picture.width)//2,(size[1]-picture.height)//2))
        return canvas

    @staticmethod
    def _standby_actor(size, elapsed, motion='patrol', background=SOFT):
        """Original geometric sentry when an optional local clip is unavailable.

        Pure UI drawing: no photograph, external asset or observer pixels.
        """
        w,h=size
        image=Image.new('RGB',(w,h),background)
        draw=ImageDraw.Draw(image)
        tick=float(elapsed) if isinstance(elapsed,(float,int)) and math.isfinite(elapsed) else 0
        unit=min(w,h)
        cx=w*.5+math.sin(tick*1.5)*unit*.035
        cy=h*.48+math.sin(tick*2)*unit*.018
        radius=unit*.28
        draw.rounded_rectangle((cx-radius*1.2,cy-radius,cx+radius*1.2,cy+radius),
                               radius=unit*.12,fill=PANEL,outline=BORDER,width=max(1,round(unit*.008)))
        blink=(tick%4.6)>4.42
        eye_y=cy-unit*.025
        for side in (-1,1):
            ex=cx+side*unit*.12
            if blink:
                draw.line((ex-unit*.045,eye_y,ex+unit*.045,eye_y),fill=ACCENT,width=max(2,round(unit*.018)))
            else:
                draw.ellipse((ex-unit*.042,eye_y-unit*.055,ex+unit*.042,eye_y+unit*.055),fill=ACCENT)
        draw.arc((cx-unit*.08,cy+unit*.07,cx+unit*.08,cy+unit*.18),0,180,fill=ACCENT,width=max(2,round(unit*.012)))
        draw.line((cx,cy-radius,cx,cy-radius-unit*.09),fill=ACCENT,width=max(2,round(unit*.012)))
        dot=unit*.025
        draw.ellipse((cx-dot,cy-radius-unit*.13-dot,cx+dot,cy-radius-unit*.13+dot),fill=ACCENT)
        # Six programmes keep distinct motion beats without borrowing a
        # photograph, likeness or recognisable third-party character pose.
        pulse=math.sin(tick*3)
        hand_y=cy+unit*.12
        hand_x=cx+unit*.39
        if motion in ('warning','megaphone','salute','heart'):
            hand_y=cy-unit*(.23+.035*pulse)
        elif motion in ('straight','combo','barrage'):
            hand_x=cx+unit*(.37+.025*pulse)
        arm_width=max(2,round(unit*.018))
        draw.line((cx+radius*1.05,cy+unit*.08,hand_x,hand_y),fill=ACCENT,width=arm_width)
        draw.ellipse((hand_x-unit*.035,hand_y-unit*.035,hand_x+unit*.035,hand_y+unit*.035),fill=ACCENT)
        left_x=cx-unit*.39
        left_y=cy+unit*(.10+.02*pulse)
        draw.line((cx-radius*1.05,cy+unit*.08,left_x,left_y),fill=ACCENT,width=arm_width)
        draw.ellipse((left_x-unit*.035,left_y-unit*.035,left_x+unit*.035,left_y+unit*.035),fill=ACCENT)
        if motion in ('arms','frown'):
            for side in (-1,1):
                ex=cx+side*unit*.12
                draw.line((ex-unit*.045,eye_y-unit*.085,ex+unit*.045,eye_y-unit*.085),
                          fill=MUTED,width=max(1,round(unit*.012)))
        if motion in ('straight','combo','barrage'):
            shield=(cx-unit*.09,cy+unit*.16,cx+unit*.09,cy+unit*.35)
            draw.rounded_rectangle(shield,radius=unit*.035,fill=PANEL,outline=ACCENT,width=arm_width)
            draw.line((cx-unit*.04,cy+unit*.25,cx-unit*.005,cy+unit*.29,cx+unit*.055,cy+unit*.21),
                      fill=ACCENT,width=arm_width)
        return image

    @staticmethod
    def _guard_layout(size):
        """Centre the character above small copy, without visitor seats or counters."""
        w,h=max(240,int(size[0])),max(160,int(size[1]))
        scale=min(w/440,h/360)
        margin=max(10,round(12*scale));gap=max(5,round(10*scale))
        top=max(26,round(34*scale));bottom=max(34,round(36*scale))
        copy_height=max(42,min(64,round(h*.28)),round(60*scale))
        copy_bottom=h-bottom-gap;copy_top=copy_bottom-copy_height
        body_top=top+gap;body_bottom=copy_top-gap
        side=max(16,min(w-2*margin,body_bottom-body_top))
        actor_x=(w-side)//2
        actor_y=body_top+max(0,(body_bottom-body_top-side)//2)
        return dict(size=(w,h),scale=scale,margin=margin,gap=gap,top=top,bottom=bottom,
                    actor=(actor_x,actor_y,actor_x+side,actor_y+side),actor_size=(side,side),
                    copy=(margin,copy_top,w-margin,copy_bottom),observers=(),
                    button_reserved=max(64,round(100*scale)))

    def _preview_actor(self,size,elapsed,clip,background):
        """Play the approved poses with subtle motion, without regenerating the face."""
        index=PREVIEW_POSES.get(clip,1)
        inner=(max(1,round(size[0]*.97)),max(1,round(size[1]*.97)))
        key=('actor-preview',index,inner)
        picture=self._scaled.get(key)
        if picture is None:
            picture=ImageOps.contain(self._preview_poses[index],inner,Image.Resampling.BILINEAR)
            self._cache(key,picture)
        else:
            self._scaled.move_to_end(key)
        tick=float(elapsed) if isinstance(elapsed,(float,int)) and math.isfinite(elapsed) else 0
        offset=round(math.sin(tick*2)*max(1,min(size)*.008))
        canvas=Image.new('RGB',size,background)
        canvas.paste(picture,((size[0]-picture.width)//2,(size[1]-picture.height)//2+offset))
        return canvas

    def _paint_actor(self,image,layout,state,elapsed,background=SOFT):
        """Share the same programme and imported clip timing in both layouts."""
        size=layout['actor_size']
        if state.clip in self._clips:
            self._warm_clip(state.clip,size)
            clip=self._clips[state.clip]
            frame=self._scaled_frame(state.clip,clip.index_at(state.local_ms),size)
            try:clock=max(0,float(elapsed))*1000
            except (ValueError,TypeError):clock=0
            if state.step_ms<100 and (state.step_index>0 or clock>=self.program.duration_ms):
                prior=self.program.state((clock-state.step_ms-.001)/1000)
                if prior.clip in self._clips:
                    previous_clip=self._clips[prior.clip]
                    previous_frame=self._scaled_frame(prior.clip,previous_clip.index_at(prior.local_ms),size)
                    frame=Image.blend(self._actor_canvas(previous_frame,size),self._actor_canvas(frame,size),
                                      min(1,state.step_ms/100))
        elif self._preview_poses:
            frame=self._preview_actor(size,elapsed,state.clip,background)
        else:
            frame=self._standby_actor(size,elapsed,state.clip,background=background)
        self._round_image(image,frame,layout['actor'],max(8,round(12*layout['scale'])),background)

    @staticmethod
    def _guard_lines(draw,text,font,width,max_lines=None):
        lines=[];line=''
        for character in text:
            candidate=line+character
            if line and draw.textbbox((0,0),candidate,font=font)[2]>width:
                lines.append(line);line=character
            else:line=candidate
        if line:lines.append(line)
        if max_lines is not None and len(lines)>max_lines:
            lines=lines[:max_lines]
            while lines[-1] and draw.textbbox((0,0),lines[-1]+'…',font=font)[2]>width:
                lines[-1]=lines[-1][:-1]
            lines[-1]+='…'
        return lines

    def render_guard(self, size, elapsed, *, protected=False, preview=False, protection_pending=False):
        layout=self._guard_layout(size);w,h=layout['size'];scale=layout['scale']
        margin=layout['margin'];state=self.program.state(elapsed)
        image=Image.new('RGB',(w,h),BG);draw=ImageDraw.Draw(image)
        draw.rounded_rectangle((0,0,w-1,h-1),max(10,round(12*scale)),outline=BORDER,width=1)
        header_font=self._font(max(11,round(12*scale)))
        small_font=self._font(max(11,round(12*scale)))
        secondary_font=self._font(max(11,round(11*scale)))
        header='窥贼 · 守护者'
        header_h=draw.textbbox((0,0),header,font=header_font)[3]
        draw.text((margin,max(6,(layout['top']-header_h)//2)),header,font=header_font,fill=TEXT,anchor='lt')
        draw.line((0,layout['top'],w,layout['top']),fill=BORDER,width=1)
        self._paint_actor(image,layout,state,elapsed,background=BG)
        status=('效果预览' if preview else '屏幕保护已启动' if protected else
                '保护未完成' if protection_pending else '仅提醒 · 未遮挡')
        x0,y0,x1,y1=layout['copy'];width=x1-x0
        line_h=max(small_font.size+3,round(small_font.size*1.4))
        secondary_h=max(secondary_font.size+3,round(secondary_font.size*1.4))
        gap=max(4,round(5*scale))
        request_text=('请检查所选窗口。' if protection_pending and not protected and not preview
                      else '请停止观看此屏幕，想看先问我。')
        request=self._guard_lines(draw,request_text,small_font,width)
        available=y1-y0-line_h-gap-len(request)*line_h-gap
        phrase_lines=max(0,min(2,available//secondary_h))
        embedded_caption=state.clip in self._clips and self._clips[state.clip].has_caption
        phrase=self._guard_lines(draw,state.phrase,secondary_font,width,phrase_lines) if phrase_lines and not embedded_caption else []
        height=line_h+gap+len(request)*line_h+(gap+len(phrase)*secondary_h if phrase else 0)
        y=y0+max(0,(y1-y0-height)//2)
        centre=(x0+x1)/2
        draw.text((centre,y),status,font=small_font,fill=ACCENT if protected and not preview else MUTED,anchor='mt')
        y+=line_h+gap
        for line in request:
            draw.text((centre,y),line,font=small_font,fill=TEXT,anchor='mt');y+=line_h
        if phrase:
            y+=gap
            for line in phrase:
                draw.text((centre,y),line,font=secondary_font,fill=MUTED,anchor='mt');y+=secondary_h
        footer='本机处理 · 不保存照片或录像'
        footer_width=w-2*margin-layout['button_reserved']-layout['gap']
        if draw.textbbox((0,0),footer,font=secondary_font)[2]>footer_width:
            footer='本机处理 · 不保存影像'
        footer_y=h-layout['bottom'];draw.line((0,footer_y,w,footer_y),fill=BORDER,width=1)
        footer_h=draw.textbbox((0,0),footer,font=secondary_font)[3]
        draw.text((margin,footer_y+max(4,(layout['bottom']-footer_h)//2)),footer,font=secondary_font,fill=MUTED,anchor='lt')
        return image

