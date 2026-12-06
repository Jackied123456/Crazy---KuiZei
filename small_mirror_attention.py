"""Approximate facing-screen filter, NOT eye gaze or proof of intent."""
import math

def face_pose(row):
    if row is None or len(row)<15:return None
    lx,ly,rx,ry,nx,ny,ml,mly,mr,mry=(float(value) for value in row[4:14])
    if not all(math.isfinite(v) for v in (lx,ly,rx,ry,nx,ny,ml,mly,mr,mry)):return None
    if rx<lx:lx,ly,rx,ry=rx,ry,lx,ly
    eye_distance=math.hypot(rx-lx,ry-ly)
    if eye_distance<4:return None
    ex,ey=(lx+rx)/2,(ly+ry)/2
    ux,uy=(rx-lx)/eye_distance,(ry-ly)/eye_distance
    depth=-(ml/2+mr/2-ex)*uy+(mly/2+mry/2-ey)*ux
    if depth<4:return None
    yaw=((nx-ex)*ux+(ny-ey)*uy)/eye_distance
    pitch=(-(nx-ex)*uy+(ny-ey)*ux)/depth
    return yaw,pitch

def facing_screen(candidate):
    pose=face_pose(candidate.get('row') if candidate else None)
    if pose is None:return False
    row=candidate['row']
    eye_distance=math.hypot(float(row[6])-float(row[4]),float(row[7])-float(row[5]))
    # One pixel of landmark error is a much larger angle on a distant face.
    # Keep the near-face bound and add a capped one-pixel tolerance. A clear
    # turn still fails; this remains approximate head direction, not eye gaze.
    yaw_limit=.30+min(.15,1/max(4,eye_distance))
    return abs(pose[0])<=yaw_limit and .20<=pose[1]<=.90


class FacingTimer:
    """Require fresh positive frames; tolerate one ambiguous/missing frame.

    A definite turn away resets immediately. During a miss nothing is displayed;
    only acquisition progress is retained for at most .45 seconds.
    """
    def __init__(self):self.reset()

    def reset(self):
        self.target=None;self.since=None;self.last_positive=None
        self.serial=None;self.hits=0;self.missing_since=None

    def update(self,now,serial,candidate):
        pose=face_pose(candidate.get('row')) if candidate else None
        target=candidate.get('track_id') if candidate else None
        if pose is not None and (abs(pose[0])>.45 or pose[1]<.12 or pose[1]>1.05):
            self.reset();return False
        if candidate is None or not facing_screen(candidate):
            if self.missing_since is None:self.missing_since=now
            if self.last_positive is not None and now-self.last_positive>.45:self.reset()
            return False
        if (self.since is None or target!=self.target or self.last_positive is None
                or now-self.last_positive>(.45 if self.missing_since is not None else .8)):
            self.target=target;self.since=now;self.hits=0;self.serial=None
        self.missing_since=None
        if serial!=self.serial:
            self.hits+=1;self.serial=serial;self.last_positive=now
        # Wall time alone must not finish acquisition on a repeated image.
        return self.last_positive-self.since>=1. and self.hits>=3


class ObserverGroup:
    """Confirm each track separately and allocate at most four stable seats.

    Only transient IDs/timing are retained, never frames, portraits or features.
    A missing seat immediately returns None; its ID is briefly reserved so a
    one-frame miss cannot shuffle the other viewers or replay an old portrait.
    """
    LIMIT = 4
    SEAT_GRACE = .45

    def __init__(self):self.reset()

    def reset(self):
        self.timers={};self.seen={};self.shown={};self.seats=[];self.serial=None

    def update(self,now,serial,candidates,attentive=True):
        current={item['track_id']:item for item in candidates if item.get('track_id') is not None}
        fresh=self.serial is None or serial>self.serial
        if fresh:self.serial=serial
        for key,timer in list(self.timers.items()):
            if key not in current:timer.update(now,serial,None)
            if now-self.seen.get(key,now)>2:
                self.timers.pop(key,None);self.seen.pop(key,None);self.shown.pop(key,None)
        ready={}
        for key,item in current.items():
            timer=self.timers.setdefault(key,FacingTimer())
            if fresh:self.seen[key]=now
            if not attentive or timer.update(now,serial,item):
                ready[key]=item
                if fresh:self.shown[key]=now
        # Keep a seat only while the same target remains current or briefly
        # absent. A turn/quality failure never retains its image in that seat.
        for index,key in enumerate(self.seats):
            if key is not None and key not in ready and now-self.shown.get(key,-math.inf)>self.SEAT_GRACE:
                self.seats[index]=None
        for key in ready:
            if key in self.seats:continue
            if None in self.seats:self.seats[self.seats.index(None)]=key
            elif len(self.seats)<self.LIMIT:self.seats.append(key)
        while self.seats and self.seats[-1] is None:self.seats.pop()
        return [ready.get(key) for key in self.seats]
