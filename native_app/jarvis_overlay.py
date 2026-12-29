"""Native JARVIS visualization with an estimated, text-driven speech envelope."""
from __future__ import annotations

import math
import random
import re
import time
from bisect import bisect_right

from PyQt5.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QRadialGradient, QPolygonF, QPixmap
from PyQt5.QtWidgets import QWidget


def clamp(n, lo, hi):
    return max(lo, min(hi, n))


def _font(px: float, weight=QFont.Normal, spacing=100.0):
    f = QFont("Arial")
    f.setPixelSize(max(8, round(px)))
    f.setWeight(weight)
    f.setLetterSpacing(QFont.PercentageSpacing, spacing)
    f.setStyleStrategy(QFont.PreferAntialias)
    return f


class SpeechEnvelope:
    """A lightweight estimate of spoken syllables, not an audio waveform.

    The panel receives HA playback state and spoken text, not the audio itself.
    Build irregular peaks and natural word/punctuation pauses once per utterance.
    The real playback-start/finish statuses gate these peaks. No TTS is invoked.
    """

    _TOKENS = re.compile(r"[^\W_]+(?:['’][^\W_]+)*|[.,!?;:…–—]", re.UNICODE)
    _VOWELS = re.compile(r"[aeiouy]+", re.IGNORECASE)
    _PAUSE = {",": 0.16, ";": 0.22, ":": 0.20, ".": 0.30, "!": 0.31,
              "?": 0.31, "…": 0.40, "–": 0.19, "—": 0.20}

    def __init__(self, text: str, request_id: int = 0):
        text = " ".join(str(text or "").split())[:8000]
        self._fallback = not bool(text)
        # Use deterministic per-utterance accents rather than noise every frame.
        seed = int(request_id) ^ sum((i + 1) * ord(ch) for i, ch in enumerate(text))
        rng = random.Random(seed)
        tokens = self._TOKENS.findall(text)
        if not tokens or not any(token[0].isalnum() for token in tokens):
            # Older backends may not supply a spoken response. Keep a varied,
            # phrase-like rhythm only as long as playback is reported active.
            self._fallback = True
            tokens = ["ready", "when", "you", "are", ".", "always", "here", "to", "help", ","]
        self._ends = []
        self._peaks = []
        duration = 0.0

        def add(seconds, peak):
            nonlocal duration
            duration += seconds
            self._ends.append(duration)
            self._peaks.append(peak)

        words = 0
        chars = 0
        punctuation_seconds = 0.0
        for token in tokens:
            if token in self._PAUSE:
                pause = self._PAUSE[token]
                add(pause, 0.0)
                punctuation_seconds += pause
                continue
            words += 1
            chars += len(token)
            count = self._syllables(token)
            for index in range(count):
                accented = index == 0 or (count > 2 and index == count - 2)
                amp = rng.uniform(0.78, 1.0) if accented else rng.uniform(0.38, 0.80)
                if count == 1 and len(token) <= 2:
                    amp *= rng.uniform(0.70, 0.95)
                add(rng.uniform(0.135, 0.235) * (1.07 if accented else 0.93), amp)
            add(rng.uniform(0.025, 0.068), 0.0)

        # Match typical announcement pace instead of treating letters as
        # equal-duration notes; extra punctuation time is represented above.
        if duration > 0 and words:
            estimated = max(words / 2.65, chars / 15.5) + punctuation_seconds
            factor = clamp(estimated / duration, 0.75, 1.45)
            self._ends = [end * factor for end in self._ends]
        self.duration = self._ends[-1] if self._ends else 0.0

    @classmethod
    def _syllables(cls, word):
        if word.isdecimal():
            return max(1, min(12, len(word)))
        if not word.isascii():
            # Avoid pretending to phonemically analyze an arbitrary language.
            return max(1, min(12, round(len(word) / 2.0)))
        count = len(cls._VOWELS.findall(word))
        if len(word) > 4 and word.lower().endswith("e") and not word.lower().endswith("le"):
            count -= 1
        return max(1, min(12, count or round(len(word) / 4.0)))

    def level_at(self, seconds: float) -> float:
        if self.duration <= 0 or seconds < 0:
            return 0.0
        if self._fallback:
            seconds %= self.duration + 0.25
        if seconds >= self.duration:
            return 0.0
        index = bisect_right(self._ends, seconds)
        peak = self._peaks[index]
        if not peak:
            return 0.0
        start = self._ends[index - 1] if index else 0.0
        fraction = (seconds - start) / max(0.001, self._ends[index] - start)
        # Fast but rounded attack and decay, with emphasis inside a syllable.
        return peak * max(0.0, math.sin(math.pi * fraction ** 0.78)) ** 0.56


class AssistantOverlay(QWidget):
    """Full-screen organic particle cloud driven by the existing assistant state.

    Geometry is generated once, then rendered in batches of points.  Nothing is
    downloaded, decoded, or written to disk during a session.
    """

    # Start at a realistic Raspberry Pi budget rather than freezing while
    # the original 12k-particle renderer gradually reduces its detail.
    PARTICLES = 4500
    FRAME_INTERVAL_MS = 33
    MOTION_STEP = 1.0 / 30.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setAttribute(Qt.WA_AcceptTouchEvents, True)
        self.setMouseTracking(True)
        self.stage = "idle"
        self.command = ""
        self.response = ""
        self.spoken_response = ""
        self.status_text = "Standing by."
        self.error_text = ""
        self.request_id = 0
        self.phase = 0.0
        self._active = False
        self._status_signature = None
        self._energy = 0.0
        self._delayed_energy = [0.0] * 10
        self._flow = 0.0
        self._speech_active = False
        self._speech_delegated = False
        self._speech_elapsed = 0.0
        self._speech_envelope = None
        self._motion_accumulator = 0.0
        self._last_motion_tick = time.monotonic()
        self._particles, self._stars = self._make_cloud()
        self._detail_levels = (self.PARTICLES, 3200, 2200, 1500)
        self._detail_index = 0
        self._slow_frames = 0
        self._visible_particles = self._particles
        self._pens = self._make_pens()
        self._background = QPixmap()
        self._previous_motion = (self.phase, self._flow, self._energy, tuple(self._delayed_energy))
        self.animation = QTimer(self)
        self.animation.setTimerType(Qt.PreciseTimer)
        self.animation.setInterval(self.FRAME_INTERVAL_MS)
        self.animation.timeout.connect(self.advance_animation)
        self.hide()

    @classmethod
    def _make_cloud(cls):
        rng = random.Random(0x4A415256)
        points = []
        # Folded 3-D plumes. Each curve has its own twist, breadth and depth.
        # Negative z recedes; positive z is closer to the viewer.
        plumes = [
            ( 0.11, -0.91,  0.18, 0.35,  0.60),
            (-0.71, -0.58, -0.18, 0.31, -0.95),
            (-0.91,  0.08,  0.12, 0.24,  0.95),
            (-0.55,  0.64, -0.30, 0.31, -0.95),
            ( 0.04,  0.93,  0.15, 0.25,  0.60),
            ( 0.62,  0.60,  0.22, 0.29, -0.92),
            ( 0.91, -0.02, -0.17, 0.26,  0.85),
            ( 0.53, -0.69,  0.32, 0.31, -0.74),
            ( 0.30, -0.34, -0.75, 0.29,  0.79),
        ]
        for i in range(cls.PARTICLES):
            if i < int(cls.PARTICLES * 0.81):
                dx,dy,dz,breadth,twist=plumes[i % len(plumes)]
                t = rng.random() ** 0.76
                angle = rng.random()*math.tau
                # The ribbon is dense at its outer folds and diffuse inside.
                shell = 0.62 + 0.38*rng.random() if rng.random() < 0.66 else rng.random()**0.67
                spread = breadth*(0.26 + 0.88*math.sin(t*math.pi*0.83))
                bend = twist*math.sin(t*math.pi)*0.24
                tangent_x,tangent_y=-dy,dx
                mag=max(0.01,math.hypot(tangent_x,tangent_y))
                tangent_x/=mag
                tangent_y/=mag
                a = angle + twist*t*3.5
                fold = 1.0 + 0.28*math.sin(3*a + t*8.0) + 0.12*math.sin(5*a-t*11.0)
                around = math.cos(a)*spread*shell*fold + bend
                across = math.sin(a)*spread*shell*(0.65+0.32*math.sin(t*6.0+angle))
                # Turbulent sheet with tapered tip and layered cross section.
                lean = 0.10*math.sin(t*6.0+twist)
                x = dx*(0.16+0.82*t) + tangent_x*around + lean*dy
                y = dy*(0.16+0.82*t) + tangent_y*around - lean*dx
                z = dz*t + across + 0.11*math.sin(t*7.0+twist)
                grit = 0.015 + 0.025*t
                x += rng.gauss(0,grit)
                y += rng.gauss(0,grit)
                z += rng.gauss(0,grit)
            else:
                # A compact interior ember, interleaved with the plume roots.
                a=rng.random()*math.tau
                zz=rng.uniform(-1,1)
                rr=(rng.random()**0.69)*0.50
                l=math.sqrt(1-zz*zz)
                x=math.cos(a)*l*rr
                y=math.sin(a)*l*rr
                z=zz*rr
                t=0.1
            # Colour is spatial and persistent, so the particle material
            # rotates naturally instead of flickering random pixels.
            radial=math.sqrt(x*x+y*y+z*z)
            if radial < 0.46 and (y > -0.18 or rng.random()<0.2):
                material=2 if rng.random() < 0.72 else 1
            elif x > 0.08 and y < 0.48 and rng.random() < 0.66:
                material=1
            else:
                material=0
            shine=2 if rng.random()<0.12 else (1 if rng.random()<0.58 else 0)
            # Tiny per-particle displacement coefficients make the surface
            # breathe without computing thousands of trigonometric functions
            # per frame. The global oscillator weights change continuously.
            wave=0.13*math.sin(8*x+5*z+3*y)
            ripple=0.11*math.cos(7*y-5*x+3*z)
            # Precompute a radial travel band and a local wave phase.
            travel=min(7.99,radial*7.8)
            band=int(travel)
            frac=travel-band
            wave_sin=math.sin(radial*11.2+1.4*z+2.1*x)
            wave_cos=math.cos(radial*11.2+1.4*z+2.1*x)
            points.append((x,y,z,wave,ripple,material,shine,band,frac,wave_sin,wave_cos))
        stars=[]
        for i in range(105):
            angle=rng.random()*math.tau
            distance=0.58+rng.random()*0.98
            stars.append((angle,distance,rng.uniform(0.3,1.4),rng.uniform(0,math.tau)))
        # An even, deterministic subset retains all plume directions if the
        # slower Pi needs to reduce point density to meet its frame budget.
        rng.shuffle(points)
        return points,stars

    @staticmethod
    def _make_pens():
        colors=((219,239,252),(112,246,234),(255,216,162))
        pens=[]
        for r,g,b in colors:
            for depth in range(3):
                for shine in range(3):
                    alpha=min(250,(92,154,211)[depth] + (0,22,39)[shine])
                    pen=QPen(QColor(r,g,b,alpha))
                    pen.setWidthF((1.45,1.95,2.55)[shine])
                    pen.setCapStyle(Qt.RoundCap)
                    pens.append(pen)
        return pens

    def is_active(self) -> bool:
        return bool(self._active and self.stage != "idle")

    def _start_timer_if_needed(self):
        if not self.animation.isActive():
            self._last_motion_tick = time.monotonic()
            self._motion_accumulator = 0.0
            self._previous_motion = (self.phase, self._flow, self._energy, tuple(self._delayed_energy))
            self.animation.start()

    def _reset_motion(self):
        self._energy = 0.0
        self._delayed_energy = [0.0] * 10
        self._motion_accumulator = 0.0
        self._last_motion_tick = time.monotonic()
        self._previous_motion = (self.phase, self._flow, self._energy, tuple(self._delayed_energy))

    def set_status(self, payload: object) -> bool:
        data = payload if isinstance(payload, dict) else {}
        if isinstance(data.get("assistant"), dict):
            data = data.get("assistant") or {}
        stage = str(data.get("stage") or "idle").strip().lower()
        active = bool(data.get("active", stage != "idle")) and stage != "idle"
        command = str(data.get("command") or "")
        response = str(data.get("response") or "")
        spoken = str(data.get("spokenResponse") or response or "")[:8000]
        status_text = str(data.get("statusText") or "")
        error_text = str(data.get("error") or "")
        try:
            request_id = int(data.get("requestId") or 0)
        except (TypeError, ValueError, OverflowError):
            request_id = 0

        # On the current backend, a response-ready event can be marked
        # "speaking" before the HA player starts. Gate the stronger motion on
        # the existing playback-start flag. Legacy payloads without the flag
        # retain their original stage-based behavior.
        speech_delegated = bool(data.get("speechDelegated", False))
        speech_active = (active and stage == "speaking"
                         and bool(data.get("speechPlayed", True)) and not error_text)
        signature = (stage, active, command, response, spoken, status_text,
                     error_text, request_id, speech_active, speech_delegated)
        if signature == self._status_signature:
            if active and not self.isVisible():
                self._start_timer_if_needed()
                self.show()
                self.raise_()
                return True
            if not active and self.isVisible():
                self.animation.stop()
                self._reset_motion()
                self.hide()
                return True
            return False

        new_request = request_id != self.request_id or (active and not self._active)
        new_speech = speech_active and (not self._speech_active or new_request
                                        or spoken != self.spoken_response)
        self._status_signature = signature
        self.stage = stage
        self.command = command
        self.response = response
        self.spoken_response = spoken
        self.status_text = status_text
        self.error_text = error_text
        self.request_id = request_id
        self._active = active
        self._speech_active = speech_active
        self._speech_delegated = speech_delegated
        if new_request:
            self._reset_motion()
            self._speech_envelope = None
            self._speech_elapsed = 0.0
        if new_speech:
            self._speech_envelope = SpeechEnvelope(spoken, request_id)
            # updatedAt is supplied by the *local* server. Compensate for the
            # ordinary status-poll delay when possible, not for arbitrary
            # network/clock gaps. Subsequent poll updates never restart speech.
            try:
                age = (time.time() * 1000 - float(data.get("updatedAt") or 0)) / 1000
                self._speech_elapsed = age if 0.0 <= age <= 2.5 else 0.0
            except (TypeError, ValueError, OverflowError):
                self._speech_elapsed = 0.0
            self._motion_accumulator = 0.0
            self._last_motion_tick = time.monotonic()

        if active:
            self._start_timer_if_needed()
            self.show()
            self.raise_()
            self.update()
        else:
            self.animation.stop()
            self._reset_motion()
            self._speech_envelope = None
            self._speech_elapsed = 0.0
            self.hide()
        return True

    def showEvent(self, event):
        super().showEvent(event)
        if self.is_active():
            self._start_timer_if_needed()

    def hideEvent(self, event):
        self.animation.stop()
        self._reset_motion()
        self._background = QPixmap()  # no full-screen cache while not visible
        super().hideEvent(event)

    def advance_animation(self):
        now = time.monotonic()
        elapsed = max(0.0, now - self._last_motion_tick)
        self._last_motion_tick = now
        self._advance_motion(elapsed)
        self.update()

    def _advance_motion(self, elapsed):
        """Advance the 30 Hz wave model; interpolate between updates when painting."""
        if not self.is_active():
            return
        elapsed = max(0.0, float(elapsed))
        if self._speech_active:
            self._speech_elapsed += elapsed
        # After a stall don't spend a large amount of time replaying old frames;
        # the speech timeline still advances. The 300 ms wave uses virtual
        # 30 Hz motion steps irrespective of the number of Qt paints.
        self._motion_accumulator += min(elapsed, 0.10)
        step = self.MOTION_STEP
        while self._motion_accumulator + 1e-9 >= step:
            self._motion_accumulator = max(0.0, self._motion_accumulator - step)
            self._previous_motion = (self.phase, self._flow, self._energy, tuple(self._delayed_energy))
            target = 0.0
            if self._speech_active and self._speech_envelope is not None:
                target = self._speech_envelope.level_at(
                    max(0.0, self._speech_elapsed - self._motion_accumulator))
            self._energy += (target - self._energy) * (0.55 if target > self._energy else 0.26)
            self._delayed_energy = [self._energy] + self._delayed_energy[:-1]
            self.phase = (self.phase + 0.028 + 0.028 * self._energy) % (math.pi * 400.0)
            self._flow = (self._flow + 0.12 + 0.20 * self._energy) % math.tau

    def _visual_motion(self):
        """Interpolate one step behind the simulation, avoiding 0/2-step hops."""
        old_phase, old_flow, old_energy, old_history = self._previous_motion
        fraction = clamp(self._motion_accumulator / self.MOTION_STEP, 0.0, 1.0)
        phase = old_phase + ((self.phase-old_phase) % (math.pi*400.0))*fraction
        flow = old_flow + ((self._flow-old_flow) % math.tau)*fraction
        energy = old_energy + (self._energy-old_energy)*fraction
        history = [a+(b-a)*fraction for a,b in zip(old_history,self._delayed_energy)]
        return phase, flow, energy, history

    def mousePressEvent(self, event):
        event.accept()

    def touchEvent(self, event):
        event.accept()

    def _draw_cloud(self, p, cx, cy, radius, phase, flow, energy, history):
        # Voice-like peaks drive a spring-like outward
        # expansion; a delayed wave travels toward the tips of the plumes.
        yaw=phase*0.31
        pitch=0.34*math.sin(phase*0.38)+0.13
        bank=0.21*math.sin(phase*0.29)
        ca,sa=math.cos(yaw),math.sin(yaw)
        cb,sb=math.cos(pitch),math.sin(pitch)
        cc,sc=math.cos(bank),math.sin(bank)
        a=math.sin(phase*2.25)
        b=math.cos(phase*1.65)
        fs,fc=math.sin(flow),math.cos(flow)
        scale=radius*(0.73+energy*0.125+0.016*math.sin(phase*1.1))
        limit=radius*0.975
        limit2=limit*limit
        batches=[[] for _ in self._pens]
        for x,y,z,wave,ripple,material,shine,band,frac,ws,wc in self._visible_particles:
            pulse=history[band]+(history[band+1]-history[band])*frac
            crest=wc*fs-ws*fc
            flutter=ws*fs+wc*fc
            # Each syllable makes the core contract/expand and sends a soft
            # travelling fold across the plume. No uniform flashing.
            stretch=1+0.20*pulse+(0.43+1.55*pulse)*(wave*a+ripple*b)+0.11*pulse*crest
            curl=(0.08+0.31*pulse)*(crest*0.7+0.3*b)
            xx=(x-y*curl)*stretch + 0.16*pulse*ripple
            yy=(y+x*curl)*stretch - 0.18*pulse*wave
            zz=z*(1+0.25*pulse) + wave*b*(0.45+1.65*pulse)+0.105*pulse*flutter
            u=xx*ca+zz*sa
            v=-xx*sa+zz*ca
            depth=yy*sb+v*cb
            vert=yy*cb-v*sb
            horiz=u*cc-vert*sc
            vert=u*sc+vert*cc
            perspective=1.0+depth*0.14
            px=horiz*scale*perspective
            py=vert*scale*perspective
            # Soft boundary preserves the delicate circular silhouette.
            rr=px*px+py*py
            if rr>limit2:
                dist=math.sqrt(rr)
                soften=(limit+min(radius*0.028,(dist-limit)*0.13))/dist
                px*=soften
                py*=soften
            depth_index=0 if depth<-0.18 else (2 if depth>0.19 else 1)
            batches[material*9+depth_index*3+shine].append(QPointF(cx+px,cy+py))
        p.setRenderHint(QPainter.Antialiasing, True)
        # Back-to-front by depth, independent of material.
        for depth in range(3):
            for material in range(3):
                for shine in range(3):
                    idx=material*9+depth*3+shine
                    if batches[idx]:
                        p.setPen(self._pens[idx])
                        p.drawPoints(QPolygonF(batches[idx]))

    def _record_render_duration(self, seconds):
        # A 33 ms frame must leave headroom for the rest of the UI. Reduce
        # detail after sustained pressure, never oscillate between tiers.
        if seconds > 0.022:
            self._slow_frames += 1
        else:
            self._slow_frames = max(0, self._slow_frames - 1)
        if self._slow_frames >= 4 and self._detail_index < len(self._detail_levels) - 1:
            self._detail_index += 1
            self._visible_particles = self._particles[:self._detail_levels[self._detail_index]]
            self._slow_frames = 0

    def _background_for_size(self, w, h, cx, cy, radius):
        if self._background.size() == self.size() and not self._background.isNull():
            return self._background
        self._background = QPixmap(w,h)
        bg_painter = QPainter(self._background)
        bg = QRadialGradient(QPointF(cx,cy),max(w,h)*0.66)
        bg.setColorAt(0,QColor("#152e40"))
        bg.setColorAt(0.43,QColor("#0b1d2c"))
        bg.setColorAt(1,QColor("#040b14"))
        bg_painter.fillRect(self.rect(),bg)
        bg_painter.setPen(Qt.NoPen)
        atmosphere = QRadialGradient(QPointF(cx,cy),radius*1.23)
        atmosphere.setColorAt(0,QColor(31,117,125,46))
        atmosphere.setColorAt(0.56,QColor(21,88,118,22))
        atmosphere.setColorAt(1,QColor(0,0,0,0))
        bg_painter.setBrush(atmosphere)
        bg_painter.drawEllipse(QPointF(cx,cy),radius*1.23,radius*1.23)
        bg_painter.end()
        return self._background

    def paintEvent(self, event):
        started=time.perf_counter()
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing,True)
        w,h=max(1,self.width()),max(1,self.height())
        unit=max(0.55,min(w/1280,h/800))
        phase,flow,energy,history=self._visual_motion()
        cx,cy=w*0.5,h*0.46
        radius=min(w*0.39,h*0.345)
        p.drawPixmap(0,0,self._background_for_size(w,h,cx,cy,radius))
        # A single fine boundary ring, with a faint moving highlight.
        ring=radius*1.02
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(159,211,221,86),max(0.75,unit*1.0)))
        p.drawEllipse(QPointF(cx,cy),ring,ring)
        p.setPen(QPen(QColor(163,240,240,136+int(energy*50)),unit*1.25,Qt.SolidLine,Qt.RoundCap))
        p.drawArc(QRectF(cx-ring,cy-ring,ring*2,ring*2),round((phase*15+30)*16)%5760,round((18+energy*22)*16))
        p.setPen(Qt.NoPen)
        for ang,dist,size,offset in self._stars:
            star_angle=ang+phase*0.012
            sx=cx+math.cos(star_angle)*radius*dist
            sy=cy+math.sin(star_angle)*radius*dist*0.82
            alpha=int(25+55*(0.5+0.5*math.sin(phase*0.55+offset)))
            p.setBrush(QColor(154,225,239,alpha))
            p.drawEllipse(QPointF(sx,sy),size*unit,size*unit)
        # A soft amber/cyan ember is behind the point cloud, not a fake lens flare.
        warm=QRadialGradient(QPointF(cx-radius*0.055,cy+radius*0.055),radius*0.42)
        warm.setColorAt(0,QColor(255,177,105,64+int(energy*77)))
        warm.setColorAt(0.45,QColor(240,132,104,19))
        warm.setColorAt(1,QColor(0,0,0,0))
        p.setBrush(warm)
        p.drawEllipse(QPointF(cx-radius*0.055,cy+radius*0.055),radius*0.42,radius*0.42)
        cool_x=cx+radius*0.22*math.cos(phase*0.23)
        cool_y=cy-radius*(0.19+0.06*math.sin(phase*0.23))
        cool=QRadialGradient(QPointF(cool_x,cool_y),radius*0.47)
        cool.setColorAt(0,QColor(72,245,234,28+int(energy*52)))
        cool.setColorAt(0.50,QColor(32,208,222,13))
        cool.setColorAt(1,QColor(0,0,0,0))
        p.setBrush(cool)
        p.drawEllipse(QPointF(cool_x,cool_y),radius*0.47,radius*0.47)
        self._draw_cloud(p,cx,cy,radius,phase,flow,energy,history)

        # Only real, useful information: the assistant's name, current
        # state, and optional response or actionable error from the backend.
        p.setPen(QColor("#e7f7fc"))
        p.setFont(_font(24*unit,QFont.DemiBold,150))
        p.drawText(QRectF(0,h*0.018,w,h*0.048),Qt.AlignCenter,"JARVIS")
        labels={"listening":"Listening","processing":"Preparing","speaking":"Speaking","complete":"Complete","error":"Unable to complete","idle":"Standing by"}
        state=labels.get(self.stage,self.stage.replace("_"," ").title())
        if self.stage == "speaking" and not self._speech_active:
            state = "Preparing" if self._speech_delegated and not self.error_text else "Response ready"
        color=QColor("#ffb48c") if self.stage=="error" else QColor("#a0e0df")
        p.setPen(color)
        p.setFont(_font(13*unit,QFont.Normal,110))
        p.drawText(QRectF(0,h*0.065,w,h*0.029),Qt.AlignCenter,state)

        display_text = (self.error_text or self.status_text) if self.stage=="error" else self.response
        if display_text:
            display_text=" ".join(str(display_text).split())
            if len(display_text)>300:
                display_text=display_text[:299].rstrip()+"…"
            text_box=QRectF(w*0.18,h*0.827,w*0.64,h*0.145)
            p.setPen(QColor("#f4d6c9") if self.stage=="error" else QColor("#e4eff6"))
            flags=Qt.AlignHCenter|Qt.AlignVCenter|Qt.TextWordWrap
            for size in (21,19,17,15,13):
                f=_font(size*unit,QFont.Normal)
                p.setFont(f)
                metrics=QFontMetrics(f)
                if metrics.boundingRect(text_box.toRect(),flags,display_text).height() <= text_box.height():
                    break
            if metrics.boundingRect(text_box.toRect(),flags,display_text).height()>text_box.height():
                while len(display_text)>8 and metrics.boundingRect(text_box.toRect(),flags,display_text).height()>text_box.height():
                    display_text=display_text[:-10].rstrip("… ")+"…"
            p.drawText(text_box,flags,display_text)
        p.end()
        self._record_render_duration(time.perf_counter()-started)
