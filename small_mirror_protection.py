"""Content-cover timing, independent of per-visit statistics and face storage."""
from math import ceil


class ProtectionPolicy:
    def __init__(self):
        self.cooldown_until = 0.
        self.reset()

    def reset(self):
        # Configuration changes rearm acquisition without cancelling a snooze.
        self.serial = -1
        self.last_at = None
        self.since = None
        self.signal = None
        self.hits = 0
        self.latched = False
        self.targets = {}

    def release(self, now, seconds=30):
        self.cooldown_until = now + max(0, seconds)
        self.reset()

    def remaining(self, now):
        return max(0, ceil(self.cooldown_until - now))

    def update(self, now, serial, signal, active, automatic, attentive=True, targets=None):
        """True=looking, False=confirmed away/absent, None=unknown/failed.

        Only distinct frames with gaps <= 1.25 s sustain a decision. A stalled
        image or uncertain pose can never establish absence and uncover content.
        """
        if signal is None:
            self.since = self.last_at = self.signal = None
            self.hits = 0
            self.targets.clear()
            return None
        if serial <= self.serial:
            return None
        self.serial = serial
        if self.remaining(now):
            self.since = self.last_at = self.signal = None
            self.hits = 0
            self.targets.clear()
            return None
        if self.last_at is None or now-self.last_at > 1.25 or signal != self.signal:
            self.since, self.hits = now, 0
            self.targets.clear()
        self.last_at, self.signal = now, signal
        self.hits += 1
        if not signal:
            if self.hits >= 3 and now-self.since >= 2:
                self.latched = False
                if active and automatic:
                    self.reset()
                    return 'uncover'
        elif not active and not self.latched:
            # Positive frames from different people cannot pool acquisition.
            # None retains the public bool-only policy API for older callers.
            current=('legacy',) if targets is None else tuple(dict.fromkeys(targets))
            evidence={}
            for key in current:
                since,hits,last=self.targets.get(key,(now,0,now))
                if now-last>1.25:since,hits=now,0
                evidence[key]=(since,hits+1,now)
            self.targets=evidence
            if any(hits >= (3 if attentive else 2) and now-since >= (1 if attentive else .3)
                   for since,hits,_last in evidence.values()):
                self.latched=True;return 'cover'
        return None
