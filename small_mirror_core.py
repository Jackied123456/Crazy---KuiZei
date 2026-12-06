"""Local YuNet camera core. No camera opens until CameraWorker.start().

Detection covers the complete frame and bounded magnified rear-region tiles.
Frames remain at their captured resolution. This module never saves images,
downloads models, uploads data, or identifies a person.
"""

from __future__ import annotations

import ctypes
import importlib
import math
import os
import sys
import threading
import time
from dataclasses import dataclass, field


DETECTION_SECONDS = 0.8
COOLDOWN_SECONDS = 10.0
MAX_FRAME_AGE = 0.8
MIN_FACE_PIXELS = 12
MIN_ROI_OVERLAP = 0.60
MAX_FACE_RECHECKS = 5  # A current owner plus up to four displayed observers.
MAX_DETECTION_WIDTH = 1280
PREVIEW_SCORE = 0.35
SENSITIVITY_SCORES = {"高": 0.55, "标准": 0.75}
RESOLUTIONS = {"1280×720": (1280, 720), "1920×1080": (1920, 1080),
               "1280×960": (1280, 960)}
MODEL_NAME = "face_detection_yunet_2023mar.onnx"
cv2 = None
Image = None
ImageTk = None


class PresenceGate:
    def __init__(self, threshold=DETECTION_SECONDS):
        self.threshold = threshold
        self.since = None

    def reset(self):
        self.since = None

    def update(self, now, present):
        if not present:
            self.reset()
            return False
        if self.since is None:
            self.since = now
        return now - self.since >= self.threshold


def normalize_rois(rois):
    """Accept a legacy single normalized tuple or a list; discard invalid areas."""
    if rois is None:
        return []
    try:
        values = list(rois)
    except TypeError:
        return []
    if len(values) == 4 and all(isinstance(value, (int, float)) for value in values):
        values = [values]
    result = []
    for candidate in values:
        try:
            if len(candidate) != 4:
                continue
            x1, y1, x2, y2 = (float(value) for value in candidate)
        except (TypeError, ValueError):
            continue
        if not all(math.isfinite(value) for value in (x1, y1, x2, y2)):
            continue
        left, right = sorted((max(0.0, min(1.0, x1)), max(0.0, min(1.0, x2))))
        top, bottom = sorted((max(0.0, min(1.0, y1)), max(0.0, min(1.0, y2))))
        roi = (left, top, right, bottom)
        if right > left and bottom > top and roi not in result:
            result.append(roi)
    return result


def pixel_roi(roi, width, height):
    if width <= 0 or height <= 0:
        return None
    normalized = normalize_rois(roi)
    if not normalized:
        return None
    left, top, right, bottom = normalized[0]
    # Normalized ROI borders use floor on the left/top and ceil on the far edge.
    return (max(0, min(width - 1, math.floor(left * width))),
            max(0, min(height - 1, math.floor(top * height))),
            max(1, min(width, math.ceil(right * width))),
            max(1, min(height, math.ceil(bottom * height))))


def matching_region(face, width, height, rois, min_overlap=MIN_ROI_OVERLAP):
    """Return one matching ROI index; overlapping areas never duplicate a face."""
    if face is None or width <= 0 or height <= 0:
        return None
    x, y, w, h = (float(value) for value in face)
    if not all(math.isfinite(value) for value in (x, y, w, h)) or min(w, h) <= 0:
        return None
    center_x, center_y = x + w / 2, y + h / 2
    best_index, best_fraction = None, -1.0
    for index, roi in enumerate(normalize_rois(rois)):
        left, top, right, bottom = pixel_roi(roi, width, height)
        if not (left <= center_x < right and top <= center_y < bottom):
            continue
        intersection = max(0.0, min(x + w, right) - max(x, left)) * max(
            0.0, min(y + h, bottom) - max(y, top))
        fraction = intersection / (w * h)
        if fraction >= min_overlap and fraction > best_fraction:
            best_index, best_fraction = index, fraction
    return best_index


def excluded_face(face, width, height, exclusions):
    """Exclude a face by location; never claim this is identity recognition."""
    if face is None:
        return False
    x, y, w, h = face
    if min(w, h) <= 0:
        return True
    cx, cy = x+w/2, y+h/2
    for roi in normalize_rois(exclusions):
        left, top, right, bottom = pixel_roi(roi, width, height)
        overlap = max(0, min(x+w, right)-max(x, left))*max(0, min(y+h, bottom)-max(y, top))
        if left <= cx < right and top <= cy < bottom or overlap/(w*h) >= .20:
            return True
    return False


def redact_exclusions(frame, bounds, exclusions):
    """Return a crop with all exclusion-area pixels blacked out, in memory only."""
    left, top, right, bottom = bounds
    result = frame[top:bottom, left:right].copy()
    height, width = frame.shape[:2]
    for roi in normalize_rois(exclusions):
        el, et, er, eb = pixel_roi(roi, width, height)
        xl, yt, xr, yb = max(left, el), max(top, et), min(right, er), min(bottom, eb)
        if xr > xl and yb > yt:
            result[yt-top:yb-top, xl-left:xr-left] = 0
    return result


def redact_owner(frame, bounds, boxes):
    """Redact only currently verified owner heads within an observer crop."""
    height,width=frame.shape[:2]
    areas=[((x-.15*w)/width,(y-.4*h)/height,(x+1.15*w)/width,(y+1.15*h)/height)
           for x,y,w,h in boxes]
    return redact_exclusions(frame,bounds,areas)


def safe_observer_crop(frame, face, bounds, boxes):
    """Prefer a complete face, otherwise retain its visible, non-private part.

    A collision no longer suppresses the entire portrait. Private head margins
    remain excluded; even a fully covered target retains a redacted live crop.
    The camera frame is never modified and no previous face is substituted.
    """
    boxes=list(boxes)
    x,y,w,h=face
    left,top,right,bottom=bounds
    for bx,by,bw,bh in boxes:
        pl,pt,pr,pb=bx-.15*bw,by-.4*bh,bx+1.15*bw,by+1.15*bh
        if min(right,pr)<=max(left,pl) or min(bottom,pb)<=max(top,pt):continue
        # First try to retain the complete face by trimming only excess padding.
        choices=[]
        if pr<=x:choices.append((max(left,math.ceil(pr)),top,right,bottom))
        if pl>=x+w:choices.append((left,top,min(right,math.floor(pl)),bottom))
        if pb<=y:choices.append((left,max(top,math.ceil(pb)),right,bottom))
        if pt>=y+h:choices.append((left,top,right,min(bottom,math.floor(pt))))
        if not choices:break
        left,top,right,bottom=max(choices,key=lambda rect:(rect[2]-rect[0])*(rect[3]-rect[1]))
    else:
        return frame[top:bottom,left:right].copy() if right>left and bottom>top else None

    # Split the original crop into disjoint visible rectangles. Using disjoint
    # pieces bounds the work when several private heads overlap the target.
    visible=[bounds]
    for bx,by,bw,bh in boxes:
        pl,pt,pr,pb=math.floor(bx-.15*bw),math.floor(by-.4*bh),math.ceil(bx+1.15*bw),math.ceil(by+1.15*bh)
        remaining=[]
        for left,top,right,bottom in visible:
            xl,yt,xr,yb=max(left,pl),max(top,pt),min(right,pr),min(bottom,pb)
            if xl>=xr or yt>=yb:
                remaining.append((left,top,right,bottom));continue
            for rect in ((left,top,xl,bottom),(xr,top,right,bottom),
                         (xl,top,xr,yt),(xl,yb,xr,bottom)):
                if rect[2]>rect[0] and rect[3]>rect[1]:remaining.append(rect)
        visible=remaining
    def score(rect):
        left,top,right,bottom=rect
        face_pixels=max(0,min(right,x+w)-max(left,x))*max(0,min(bottom,y+h)-max(top,y))
        return face_pixels,(right-left)*(bottom-top)
    best=max(visible,key=score,default=None)
    if best is not None and score(best)[0]>0:
        left,top,right,bottom=best
        return frame[top:bottom,left:right].copy()
    return redact_owner(frame,bounds,boxes)


def observer_crop(face, width, height, roi, eye_mode=False):
    """Expanded head/eye crop, strictly clipped to the already matched rear ROI."""
    bounds = pixel_roi(roi, width, height)
    if face is None or bounds is None or matching_region(face, width, height, [roi]) is None:
        return None
    x, y, w, h = face
    if eye_mode:
        left, top = math.floor(x + w * 0.05), math.floor(y + h * 0.12)
        right, bottom = math.ceil(x + w * 0.95), math.ceil(y + h * 0.58)
    else:
        left, top = math.floor(x - w * 0.30), math.floor(y - h * 0.60)
        right, bottom = math.ceil(x + w * 1.30), math.ceil(y + h * 1.20)
    rl, rt, rr, rb = bounds
    result = max(rl, left), max(rt, top), min(rr, right), min(rb, bottom)
    return result if result[2] > result[0] and result[3] > result[1] else None


def fit_size(source_width, source_height, target_width, target_height):
    if min(source_width, source_height, target_width, target_height) <= 0:
        raise ValueError("画面尺寸必须大于零。")
    scale = min(target_width / source_width, target_height / source_height)
    return max(1, round(source_width * scale)), max(1, round(source_height * scale))


def model_path(explicit=None):
    if explicit:
        path = os.path.abspath(os.fspath(explicit))
        if os.path.isfile(path):
            return path
        raise RuntimeError(f"YuNet 本地模型不存在：{path}。程序不会联网下载或回退旧检测器。")
    directories = []
    if getattr(sys, "_MEIPASS", None):
        directories.append(os.path.join(sys._MEIPASS, "models"))
    directories.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "models"))
    for directory in directories:
        path = os.path.join(directory, MODEL_NAME)
        if os.path.isfile(path):
            return path
    raise RuntimeError(f"缺少 YuNet 本地模型：models/{MODEL_NAME}。请重新完整解压程序；不会回退旧检测器。")


def load_dependencies():
    global cv2, Image, ImageTk
    cv2 = importlib.import_module("cv2")
    Image = importlib.import_module("PIL.Image")
    ImageTk = importlib.import_module("PIL.ImageTk")
    if not hasattr(cv2, "FaceDetectorYN"):
        raise RuntimeError("当前 OpenCV 缺少 YuNet 接口，请使用附带的 OpenCV 4.12 运行环境。")


def sensitivity_threshold(sensitivity):
    if sensitivity not in SENSITIVITY_SCORES:
        raise ValueError("灵敏度请选择“高”或“标准”。")
    return SENSITIVITY_SCORES[sensitivity]


def resolution_size(resolution):
    key = str(resolution).strip().replace("x", "×").replace("X", "×")
    if key not in RESOLUTIONS:
        raise ValueError("相机分辨率请选择 1280×720、1920×1080 或 1280×960。")
    return RESOLUTIONS[key]


@dataclass
class DetectionResult:
    face: tuple | None = None
    roi: tuple | None = None
    region_index: int | None = None
    faces: list = field(default_factory=list)


@dataclass
class FacePacket:
    serial: int = 0
    timestamp: float = 0.0
    frame: object = None
    face: tuple | None = None
    roi: tuple | None = None
    region_index: int | None = None
    faces: list = field(default_factory=list)
    error: str = ""
    ready: bool = False
    capture_info: str = ""
    identity_ready: bool = False
    identity_version: int = 0
    owner_boxes: list = field(default_factory=list)
    private_boxes: list = field(default_factory=list)
    enrollment_status: dict = field(default_factory=dict)
    enrollment_samples: list = field(default_factory=list)


FramePacket = FacePacket


def face_landmark_quality(row):
    """Check the five-point geometry, not landmark visibility or identity.

    YuNet returns coordinates even for some weak background candidates. Finite
    values alone do not prove they describe a face. All tolerances are relative
    to the native face box so the same checks apply to distant/tilted heads.
    """
    try:
        if len(row) < 15:
            return False, '五官信息不足'
        values = [float(value) for value in row[:14]]
    except (TypeError, ValueError, OverflowError):
        return False, '五官信息无效'
    if not all(math.isfinite(value) for value in values):
        return False, '五官信息无效'
    x,y,w,h = values[:4]
    if min(w,h) <= 0:
        return False, '人脸尺寸无效'
    points = list(zip(values[4:14:2],values[5:14:2]))
    if any(not (-.12 <= (px-x)/w <= 1.12 and -.12 <= (py-y)/h <= 1.12)
           for px,py in points):
        return False, '五官位置超出脸框'
    eye1,eye2,nose,mouth1,mouth2 = points
    ex,ey = eye2[0]-eye1[0],eye2[1]-eye1[1]
    eye_distance = math.hypot(ex,ey)
    mouth_distance = math.dist(mouth1,mouth2)
    if not (.12*w <= eye_distance <= .95*w and .08*w <= mouth_distance <= .90*w):
        return False, '眼部或嘴部结构不完整'
    if not (.18 <= mouth_distance/eye_distance <= 1.65):
        return False, '五官比例不合理'
    eye_center = ((eye1[0]+eye2[0])/2,(eye1[1]+eye2[1])/2)
    mouth_center = ((mouth1[0]+mouth2[0])/2,(mouth1[1]+mouth2[1])/2)
    ux,uy = ex/eye_distance,ey/eye_distance
    vx,vy = -uy,ux
    mx,my = mouth_center[0]-eye_center[0],mouth_center[1]-eye_center[1]
    depth = mx*vx+my*vy
    if depth < 0:
        vx,vy,depth = -vx,-vy,-depth
    if not (.12*h <= depth <= .95*h) or abs(mx*ux+my*uy) > .60*w:
        return False, '眼部与嘴部位置不合理'
    nx,ny = nose[0]-eye_center[0],nose[1]-eye_center[1]
    if not (.03 <= (nx*vx+ny*vy)/depth <= 1.20) or abs(nx*ux+ny*uy) > .75*w:
        return False, '鼻部位置不合理'
    if abs((mouth2[0]-mouth1[0])*vx+(mouth2[1]-mouth1[1])*vy) > .30*h:
        return False, '嘴部位置不合理'
    return True, ''


def _row_overlap(first, second):
    x,y,w,h = (float(value) for value in first[:4])
    bx,by,bw,bh = (float(value) for value in second[:4])
    area = max(0,min(x+w,bx+bw)-max(x,bx))*max(0,min(y+h,by+bh)-max(y,by))
    return area/max(1,w*h+bw*bh-area), area/max(1,min(w*h,bw*bh))


def _landmark_distance(first, second):
    try:
        distances = [math.hypot(float(first[index])-float(second[index]),
                                float(first[index+1])-float(second[index+1]))
                     for index in range(4,14,2)]
        scale = max(1,min((float(first[2])+float(second[2]))/2,
                          (float(first[3])+float(second[3]))/2))
        return sum(distances)/len(distances)/scale
    except (TypeError,ValueError,IndexError,OverflowError):
        return math.inf


def same_face_rows(first, second):
    """Merge mapped duplicate landmarks without collapsing adjacent heads."""
    iou,containment = _row_overlap(first,second)
    first_good,_ = face_landmark_quality(first)
    second_good,_ = face_landmark_quality(second)
    if first_good and second_good:
        distance = _landmark_distance(first,second)
        return (iou > .30 and distance < .30) or (containment > .85 and distance < .18)
    # Invalid geometry may remain useful for preview, but never supplies
    # evidence that an additional valid independent face was discovered.
    return iou > .30


def _interpret_faces(rows, width, height, rois, sensitivity="高", scale_x=1.0, scale_y=1.0, exclusions=None):
    threshold = sensitivity_threshold(sensitivity)
    normalized = normalize_rois(rois)
    result = DetectionResult()
    accepted = []
    if rows is None:
        return result
    for row in rows:
        try:
            if len(row)<15:continue
            x, y, w, h, score = (float(row[0]), float(row[1]), float(row[2]),
                                  float(row[3]), float(row[-1]))
        except (TypeError,ValueError,OverflowError):
            continue
        if not all(math.isfinite(value) for value in (x, y, w, h, score)) or min(w, h) <= 0:
            continue
        left, top = max(0, math.floor(x * scale_x)), max(0, math.floor(y * scale_y))
        right, bottom = min(width, math.ceil((x + w) * scale_x)), min(height, math.ceil((y + h) * scale_y))
        if right <= left or bottom <= top:
            continue
        bbox = (left, top, right - left, bottom - top)
        region = matching_region(bbox, width, height, normalized)
        excluded = excluded_face(bbox, width, height, exclusions)
        good = (not excluded and region is not None and score >= threshold and min(bbox[2:]) >= MIN_FACE_PIXELS)
        try:
            mapped = list(float(value) for value in row)
        except (TypeError,ValueError,OverflowError):
            continue
        mapped[:4] = [x*scale_x,y*scale_y,w*scale_x,h*scale_y]
        for coordinate in range(4,14):
            mapped[coordinate] *= scale_x if coordinate%2==0 else scale_y
        geometry,reason = face_landmark_quality(mapped)
        if geometry and any(not (0 <= mapped[index] < width and 0 <= mapped[index+1] < height)
                            for index in range(4,14,2)):
            geometry,reason = False,'五官超出相机画面'
        confirmed = bool(geometry and score>=SENSITIVITY_SCORES['高'] and min(bbox[2:])>=MIN_FACE_PIXELS)
        if geometry and not confirmed:reason='人脸候选不够清楚'
        candidate = {"bbox": bbox, "confidence": score, "accepted": bool(good and confirmed), "row": mapped,
                     "region_index": region, "excluded": excluded,"detection_accepted":good,
                     "face_confirmed":confirmed,"face_quality_reason":reason}
        result.faces.append(candidate)
        if candidate['accepted']:
            accepted.append(candidate)
    if accepted:
        selected = max(accepted, key=lambda item: (item["bbox"][2] * item["bbox"][3], item["confidence"]))
        result.face = selected["bbox"]
        result.region_index = selected["region_index"]
        result.roi = normalized[result.region_index]
    return result


def classify_faces(detection, rois, enrolled, enrolling=False, preferred_track=None):
    """Keep protective presence distinct from permission to display a face."""
    eligible=[]
    for item in detection.faces:
        detected=item.get('detection_accepted',item.get('accepted',False))
        item['detection_accepted']=detected
        role=item.get('identity','uncertain')
        confirmed=item.get('face_confirmed',True)
        item['protection_candidate']=bool(detected and confirmed and role=='other' and enrolled and not enrolling)
        item['accepted']=item['protection_candidate']
        if role=='owner':reason='本人 · 已排除'
        elif item.get('region_index') is None:reason='检测区外 · 把检测框画大一些'
        elif not confirmed:reason=item.get('face_quality_reason') or '疑似人脸 · 等待复核'
        elif not detected:reason='人脸没看清 · 调整光线或灵敏度'
        elif not enrolled:reason='先点“认识我”录入本人'
        elif enrolling:reason='录入中 · 暂停回敬'
        elif role=='other':reason=('另一张脸 · 本人已在画面中排除'
                                  if item.get('identity_source')=='same-frame' else '非本人 · 已检测到')
        else:reason=item.get('identity_hint') or '身份待确认 · 暂不触发保护'
        item['reason']=reason
        if item['accepted']:eligible.append(item)
    selected=next((item for item in eligible if preferred_track is not None
                   and item.get('track_id')==preferred_track),None)
    if selected is None:
        selected=max(eligible,key=lambda item:item['bbox'][2]*item['bbox'][3],default=None)
    detection.face=selected['bbox'] if selected else None
    detection.region_index=selected['region_index'] if selected else None
    detection.roi=rois[detection.region_index] if selected else None
    return detection


def detection_summary(packet,rois):
    if packet.frame is None:return '等待相机画面',[]
    height,width=packet.frame.shape[:2]
    inside=[item for item in packet.faces
        if matching_region(item['bbox'],width,height,rois) is not None
        and item.get('confidence',1.)>=.55]
    owners=sum(item.get('identity')=='owner' for item in inside)
    others=sum(item.get('identity')=='other' for item in inside)
    uncertain=len(inside)-owners-others
    return f'区域内 {len(inside)} 张脸 · 本人 {owners} · 非本人 {others} · 待确认 {uncertain}',inside


class YuNetDetector:
    """Full frame plus at most two zoom tiles; never digitally crop the preview.

    Rotate one search tile per frame and revisit the last small-face tile. This
    avoids losing a tiny face's track while searching the other rear regions.
    """

    def __init__(self, model_path=None):
        if cv2 is None:
            load_dependencies()
        path = globals()["model_path"](model_path)
        try:
            self.detector = cv2.FaceDetectorYN.create(path, "", (320, 320),
                                                     PREVIEW_SCORE, 0.3, 5000)
        except Exception as exc:
            raise RuntimeError(f"YuNet 本地模型无法加载：{exc}。程序不会回退旧检测器。") from exc
        if self.detector is None:
            raise RuntimeError("YuNet 本地检测器创建失败。程序不会回退旧检测器。")
        self.zoom_cursor=0
        self.focus_tile=None
        self.focus_seen=-1e9

    @staticmethod
    def zoom_tiles(width,height,rois):
        tiles=[]
        for roi in normalize_rois(rois):
            left,top,right,bottom=pixel_roi(roi,width,height)
            tw,th=min(512,right-left),min(512,bottom-top)
            if min(tw,th)<32:continue
            columns=max(1,math.ceil((right-left-tw)/384)+1)
            rows=max(1,math.ceil((bottom-top-th)/384)+1)
            for iy in range(rows):
                for ix in range(columns):
                    x=left+round((right-left-tw)*ix/max(1,columns-1))
                    y=top+round((bottom-top-th)*iy/max(1,rows-1))
                    tile=(x,y,x+tw,y+th)
                    if tile not in tiles:tiles.append(tile)
                    if len(tiles)>=64:return tiles
        return tiles

    @staticmethod
    def merge_rows(rows):
        # NMS after mapping EVERY coordinate back to the captured frame. A
        # duplicate uncertain detection must not redact a verified portrait.
        selected=[]
        for row in sorted(rows,key=lambda row:(face_landmark_quality(row)[0],float(row[-1])),reverse=True):
            duplicate=any(same_face_rows(row,other) for other in selected)
            if not duplicate:selected.append(row)
        return selected

    def confirm_candidate(self,frame,candidate,sensitivity):
        """Recheck original local context at a different scale using YuNet.

        This is a consistency check with the bundled model, not an independent
        model vote or a claim of liveness/occlusion recognition. Crops and their
        pixels are local temporaries and are never retained between frames.
        """
        height,width=frame.shape[:2]
        x,y,w,h=candidate['bbox']
        cx,cy=x+w/2,y+h/2
        context=max(96,math.ceil(max(w,h)*2.4))
        left,top=max(0,math.floor(cx-context/2)),max(0,math.floor(cy-context/2))
        right,bottom=min(width,math.ceil(cx+context/2)),min(height,math.ceil(cy+context/2))
        if right<=left or bottom<=top:return False
        crop=frame[top:bottom,left:right]
        cw,ch=right-left,bottom-top
        scale=min(3.,320/max(cw,ch))
        rw,rh=max(1,round(cw*scale)),max(1,round(ch*scale))
        review=cv2.resize(crop,(rw,rh),interpolation=cv2.INTER_LINEAR if scale>1 else cv2.INTER_AREA)
        self.detector.setInputSize((rw,rh))
        _status,rows=self.detector.detect(review)
        threshold=max(.75,sensitivity_threshold(sensitivity))
        for original in (() if rows is None else rows):
            row=[float(value) for value in original]
            if len(row)<15 or row[-1]<threshold:continue
            row[0]=row[0]*cw/rw+left;row[1]=row[1]*ch/rh+top
            row[2]*=cw/rw;row[3]*=ch/rh
            for index in range(4,14):
                row[index]=row[index]*(cw/rw if index%2==0 else ch/rh)+(left if index%2==0 else top)
            geometry,_=face_landmark_quality(row)
            iou,_=_row_overlap(candidate['row'],row)
            if geometry and iou>.25 and _landmark_distance(candidate['row'],row)<.24:
                return True
        return False

    def detect(self, frame, rois, sensitivity="高", exclusions=None):
        sensitivity_threshold(sensitivity)
        height, width = frame.shape[:2]
        if min(height, width) <= 0:
            raise ValueError("相机画面为空。")
        target_width = min(width, MAX_DETECTION_WIDTH)
        target_height = max(1, round(height * target_width / width))
        detection_frame = frame if target_width == width else cv2.resize(
            frame, (target_width, target_height), interpolation=cv2.INTER_AREA)
        try:
            self.detector.setInputSize((target_width, target_height))
            _status, rows = self.detector.detect(detection_frame)
        except Exception as exc:
            raise RuntimeError(f"YuNet 本地检测失败：{exc}。请检查模型及运行环境。") from exc
        base=_interpret_faces(rows,width,height,rois,sensitivity,
                              width/target_width,height/target_height,exclusions)
        combined=[item['row'] for item in base.faces]
        zoom_rows=[]
        tiles=self.zoom_tiles(width,height,rois)
        now=time.monotonic()
        if tiles:
            search=tiles[self.zoom_cursor%len(tiles)];self.zoom_cursor+=1
            visits=[search]
            if self.focus_tile in tiles and now-self.focus_seen<1.2 and self.focus_tile!=search:
                visits.insert(0,self.focus_tile)
            for left,top,right,bottom in visits:
                tw,th=right-left,bottom-top
                scale=min(2.,960/max(tw,th))
                zw,zh=max(1,round(tw*scale)),max(1,round(th*scale))
                zoom=cv2.resize(frame[top:bottom,left:right],(zw,zh),interpolation=cv2.INTER_LINEAR)
                try:
                    self.detector.setInputSize((zw,zh))
                    _status,extra=self.detector.detect(zoom)
                except Exception as exc:
                    raise RuntimeError(f"后方区域补充检测失败：{exc}") from exc
                for original in (() if extra is None else extra):
                    row=[float(value) for value in original]
                    row[0]=row[0]*tw/zw+left;row[1]=row[1]*th/zh+top
                    row[2]*=tw/zw;row[3]*=th/zh
                    for coordinate in range(4,14):
                        row[coordinate]=row[coordinate]*(tw/zw if coordinate%2==0 else th/zh)+(left if coordinate%2==0 else top)
                    # Ignore faces cut by a tile; the complete frame and
                    # overlapping tiles provide the uncut candidate instead.
                    if (original[0]<2 or original[1]<2 or original[0]+original[2]>zw-2
                            or original[1]+original[3]>zh-2):continue
                    combined.append(row)
                    zoom_rows.append(row)
                    if (row[-1]>=sensitivity_threshold(sensitivity) and min(row[2:4])<64
                            and matching_region(row[:4],width,height,rois) is not None):
                        self.focus_tile=(left,top,right,bottom);self.focus_seen=now
        result=_interpret_faces(self.merge_rows(combined),width,height,rois,sensitivity,exclusions=exclusions)
        reviews=0
        for item in result.faces:
            supported=any(base_item['confidence']>=sensitivity_threshold(sensitivity)
                          and base_item['face_confirmed'] and same_face_rows(item['row'],base_item['row'])
                          for base_item in base.faces)
            tiled=any(same_face_rows(item['row'],row) for row in zoom_rows)
            item['detection_source']='frame+tile' if supported and tiled else 'frame' if supported else 'tile' if tiled else 'frame'
            needs_review=bool(item['face_confirmed'] and (not supported or item['confidence']<.78
                                                       or min(item['bbox'][2:])<28))
            item['face_recheck_required']=needs_review
            # A face outside rear regions may be the current owner. It needs
            # the same evidence before its presence can exclude another face.
            if needs_review:
                item['face_confirmed']=False
                item['face_quality_reason']='疑似人脸 · 等待局部复核'
                if reviews<MAX_FACE_RECHECKS:
                    reviews+=1
                    try:
                        item['face_confirmed']=self.confirm_candidate(frame,item,sensitivity)
                    except Exception:
                        # One failed consistency check is not camera failure
                        # and never supplies affirmative evidence of a person.
                        item['face_quality_reason']='局部复核暂未完成'
                    else:
                        item['face_quality_reason']='' if item['face_confirmed'] else '疑似人脸 · 局部复核未通过'
            item['accepted']=bool(item['detection_accepted'] and item['face_confirmed'])
        eligible=[item for item in result.faces if item['accepted']]
        chosen=max(eligible,key=lambda item:(item['bbox'][2]*item['bbox'][3],item['confidence']),default=None)
        result.face=chosen['bbox'] if chosen else None
        result.region_index=chosen['region_index'] if chosen else None
        result.roi=normalize_rois(rois)[result.region_index] if chosen else None
        return result


class CameraWorker(threading.Thread):
    def __init__(self, index, owner_samples=()):
        super().__init__(daemon=True, name="LocalYuNetCamera")
        self.index = int(index)
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.packet = FacePacket()
        self.rois = []
        self.exclusions = []
        self.include_profile = True
        self.sensitivity = "高"
        self.resolution = "1280×720"
        self.capture_info = ""
        self.owner_samples = list(owner_samples)
        self.identity_version = 0
        self.commands = []
        self.phase='等待启动';self.phase_since=time.monotonic()
        self.reader=None

    def preview_latest(self):
        reader=self.reader
        return reader.latest() if reader else None

    def set_phase(self,phase):
        with self.lock:
            if phase!=self.phase:self.phase=phase;self.phase_since=time.monotonic()

    def progress(self):
        """UI reads this without waiting for a model or camera driver."""
        with self.lock:return self.phase,max(0,time.monotonic()-self.phase_since)

    def identity_command(self, action, value=None):
        with self.lock:
            if action == 'templates':
                self.identity_version += 1
                self.owner_samples = list(value)
                self.packet = FacePacket(serial=self.packet.serial+1)
            self.commands.append((action,value,self.identity_version))

    def configure(self, rois, include_profile=True, sensitivity="高", resolution="1280×720", exclusions=None):
        normalized = normalize_rois(rois)
        sensitivity_threshold(sensitivity)
        resolution_size(resolution)
        with self.lock:
            self.rois = normalized
            self.exclusions = normalize_rois(exclusions)
            # YuNet handles pose in one model; no Haar/profile-only pipeline.
            self.include_profile = bool(include_profile)
            self.sensitivity = sensitivity
            self.resolution = str(resolution).replace("x", "×").replace("X", "×")

    def latest(self):
        with self.lock:
            return self.packet

    def publish(self, frame=None, detection=None, error="", ready=False, identity_ready=False,
                identity_version=0, owner_boxes=(), private_boxes=(), enrollment_status=None, enrollment_samples=(),captured_at=None):
        detection = detection or DetectionResult()
        with self.lock:
            self.packet = FacePacket(serial=self.packet.serial + 1, timestamp=time.monotonic() if captured_at is None else captured_at,
                                     frame=frame, face=detection.face, roi=detection.roi,
                                     region_index=detection.region_index, faces=detection.faces,
                                     error=error, ready=ready, capture_info=self.capture_info,
                                     identity_ready=identity_ready,identity_version=identity_version,
                                     owner_boxes=list(owner_boxes),private_boxes=list(private_boxes),enrollment_status=enrollment_status or {},
                                     enrollment_samples=list(enrollment_samples))

    def stop(self):
        self.stop_event.set()
        self.set_phase('正在关闭相机')
        self.publish()  # Drop the live frame immediately; the driver releases in finally.

    @staticmethod
    def _request_capture(capture, resolution):
        width, height = resolution_size(resolution)
        capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        capture.set(cv2.CAP_PROP_FPS, 15)
        try:
            capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass
        try:
            accepted = bool(capture.set(cv2.CAP_PROP_ZOOM, 0))
            actual_zoom = capture.get(cv2.CAP_PROP_ZOOM)
            actual = f"，设备回报 {actual_zoom:g}" if math.isfinite(actual_zoom) else ""
            zoom = f"变焦 0 请求{'已接受' if accepted else '未接受/未支持'}{actual}"
        except Exception:
            zoom = "变焦 0 请求未支持"
        return zoom

    def run(self):
        capture = None
        try:
            self.set_phase('正在加载人脸检测模型')
            detector = YuNetDetector()
            from small_mirror_identity import SFace, OwnerTracker, Enrollment
            self.set_phase('正在加载本人核对模型')
            recognizer = SFace(cv2)
            tracker = OwnerTracker(recognizer,self.owner_samples)
            enrollment = None
            selected_track=None
            identity_version = 0
            if self.stop_event.is_set():
                return
            backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY
            self.set_phase('正在连接摄像头')
            capture = cv2.VideoCapture(self.index, backend)
            if not capture.isOpened() and not self.stop_event.is_set():
                capture.release()
                capture = cv2.VideoCapture(self.index)
            if not capture.isOpened():
                raise RuntimeError("无法开启摄像头。请检查相机编号、系统权限，或关闭占用相机的应用。")
            applied_resolution = None
            zoom_info = ""
            self.set_phase('正在设置相机分辨率')
            zoom_info=self._request_capture(capture,self.resolution)
            applied_resolution=self.resolution
            self.reader=LatestCameraFrames(capture,self.stop_event)
            self.set_phase('正在等待相机画面')
            self.reader.start()
            consumed=0;waiting_since=time.monotonic()
            while not self.stop_event.is_set():
                started = time.monotonic()
                with self.lock:
                    rois = list(self.rois)
                    exclusions = list(self.exclusions)
                    sensitivity, resolution = self.sensitivity, self.resolution
                    commands,self.commands = self.commands,[]
                for action,value,version in commands:
                    if action=='templates':
                        tracker.set_samples(value);enrollment=None;identity_version=version
                    elif action=='begin':
                        enrollment=Enrollment(recognizer,value['track_id'],automatic=value.get('auto',False)) if isinstance(value,dict) else Enrollment(recognizer,value)
                    elif action=='capture' and enrollment:enrollment.capture()
                    elif action=='manual_last_pose' and enrollment:enrollment.manual_last_capture()
                    elif action=='retry' and enrollment:enrollment.retry()
                    elif action=='cancel':enrollment=None
                if resolution != applied_resolution:
                    # Device settings are changed only after pausing. Calling
                    # capture.set concurrently with capture.read is unsafe.
                    raise RuntimeError('相机配置已更改，请暂停后重新开启。')
                self.set_phase('正在等待相机画面')
                snapshot=self.reader.take(consumed,.2)
                if self.stop_event.is_set():
                    break
                if snapshot is None:
                    if self.reader.error:raise RuntimeError(self.reader.error)
                    if time.monotonic()-waiting_since>12:
                        raise RuntimeError('相机长时间没有返回画面。请关闭占用相机的应用，检查权限或更换相机编号。')
                    continue
                consumed,captured_at,frame=snapshot;waiting_since=time.monotonic()
                height, width = frame.shape[:2]
                self.capture_info = (f"实际 {width}×{height}（请求 {resolution}） · 软件无裁切 · "
                                     f"{zoom_info} · 镜头视角由硬件决定")
                # Identity replaces the legacy spatial owner exclusion.
                self.set_phase('正在识别人脸')
                detection = detector.detect(frame, rois, sensitivity, [])
                if self.stop_event.is_set():break
                tracker.update(frame,detection.faces,time.monotonic())
                owner_boxes = tracker.owner_boxes(time.monotonic())
                private_boxes = owner_boxes+[item['bbox'] for item in detection.faces if item['identity']!='other']
                classify_faces(detection,rois,bool(tracker.samples),enrollment is not None,selected_track)
                chosen=next((item for item in detection.faces if item['bbox']==detection.face),None)
                if chosen:selected_track=chosen.get('track_id')
                if enrollment:enrollment.update(frame,detection.faces,time.monotonic())
                if self.stop_event.is_set():
                    break
                if time.monotonic()-captured_at>MAX_FRAME_AGE:
                    self.publish(error='检测耗时较长，正在处理最新画面；可关闭其他高负载程序。')
                    continue
                self.publish(frame=frame, detection=detection, ready=True, identity_ready=bool(tracker.samples),
                             identity_version=identity_version,owner_boxes=owner_boxes,
                             private_boxes=private_boxes,
                             enrollment_status=enrollment.status() if enrollment else {},
                             enrollment_samples=enrollment.samples if enrollment and enrollment.status()['done'] else [],captured_at=captured_at)
                self.set_phase('监测中')
                self.stop_event.wait(max(0.0, 1 / 6 - (time.monotonic() - started)))
        except Exception as exc:
            self.publish(error=str(exc) or "相机发生未知错误。")
        finally:
            if self.reader is not None:
                self.stop_event.set()
                # Only the capture thread owns/release()s the device. Never
                # release it from Tk while a native read is still in flight.
                self.reader.join()
            elif capture is not None:
                capture.release()
            self.set_phase('相机已关闭')


class LatestCameraFrames(threading.Thread):
    """Continuously drain the driver; overwrite one slot instead of queuing lag."""
    def __init__(self,capture,stop_event):
        super().__init__(daemon=True,name='LocalCameraFrames')
        self.capture=capture;self.stop_event=stop_event
        self.condition=threading.Condition();self.snapshot=None;self.error=''

    def latest(self):
        with self.condition:return self.snapshot

    def take(self,after,timeout):
        with self.condition:
            self.condition.wait_for(lambda:self.stop_event.is_set() or self.error or
                self.snapshot is not None and self.snapshot[0]>after,timeout)
            return self.snapshot if self.snapshot is not None and self.snapshot[0]>after else None

    def run(self):
        serial=0;failures=0
        try:
            while not self.stop_event.is_set():
                okay,frame=self.capture.read()
                if self.stop_event.is_set():break
                if not okay or frame is None:
                    failures+=1
                    if failures>=5:raise RuntimeError('相机画面已中断，请暂停后重新开启。')
                    self.stop_event.wait(.1);continue
                failures=0;serial+=1
                with self.condition:
                    self.snapshot=(serial,time.monotonic(),frame)
                    self.condition.notify_all()
        except Exception as exc:
            with self.condition:self.error=str(exc) or '读取相机失败';self.condition.notify_all()
        finally:
            self.capture.release()
            with self.condition:
                self.snapshot=None
                self.condition.notify_all()


def enable_dpi_awareness():
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


enable_dpi = enable_dpi_awareness


def desktop_bounds(root):
    if sys.platform == "win32":
        user32 = ctypes.windll.user32
        return (user32.GetSystemMetrics(76), user32.GetSystemMetrics(77),
                user32.GetSystemMetrics(78), user32.GetSystemMetrics(79),
                user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))
    width, height = root.winfo_screenwidth(), root.winfo_screenheight()
    return 0, 0, width, height, width, height
