from __future__ import annotations

import json
import math
import os
import platform
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

from PyQt6.QtCore import (
    QEasingCurve, QLoggingCategory, QMimeData, QObject, QPointF, QRectF, QSize, Qt,
    QTimer, QUrl, pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush, QColor, QDragEnterEvent, QDropEvent, QFont, QFontDatabase,
    QKeySequence, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
    QRadialGradient, QShortcut,
)
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QPushButton, QScrollArea, QSizePolicy, QTextEdit,
    QVBoxLayout, QWidget, QProgressBar,
)

def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent

BASE_DIR   = _base_dir()
CONFIG_DIR = BASE_DIR / "config"
API_FILE   = CONFIG_DIR / "api_keys.json"

# ---- REYA voice options (Gemini Live API prebuilt voices) ----
# (voice_name, label shown in Settings)
VOICE_OPTIONS: list[tuple[str, str]] = [
    ("Sulafat",    "♀ Sulafat — Warm female (default)"),
    ("Kore",       "♀ Kore — Firm female"),
    ("Aoede",      "♀ Aoede — Breezy female"),
    ("Leda",       "♀ Leda — Youthful female"),
    ("Callirrhoe", "♀ Callirrhoe — Easy-going female"),
    ("Autonoe",    "♀ Autonoe — Bright female"),
    ("Charon",     "♂ Charon — Informative male"),
    ("Puck",       "♂ Puck — Upbeat male"),
    ("Fenrir",     "♂ Fenrir — Excitable male"),
    ("Orus",       "♂ Orus — Firm male"),
    ("Enceladus",  "♂ Enceladus — Breathy male"),
]
DEFAULT_VOICE = "Sulafat"

_DEFAULT_W, _DEFAULT_H = 980, 700
_MIN_W,     _MIN_H     = 820, 580
_LEFT_W  = 148
_RIGHT_W = 340

_OS = platform.system()  # "Windows" | "Darwin" | "Linux"


class C:
    BG        = "#00060a"
    PANEL     = "#010d14"
    PANEL2    = "#010f18"
    BORDER    = "#0d3347"
    BORDER_B  = "#1a5c7a"
    BORDER_A  = "#0f4060"
    PRI       = "#00d4ff"
    PRI_DIM   = "#007a99"
    PRI_GHO   = "#001f2e"
    ACC       = "#ff6b00"
    ACC2      = "#ffcc00"
    GREEN     = "#00ff88"
    GREEN_D   = "#00aa55"
    RED       = "#ff3355"
    MUTED_C   = "#ff3366"
    TEXT      = "#8ffcff"
    TEXT_DIM  = "#3a8a9a"
    TEXT_MED  = "#5ab8cc"
    WHITE     = "#d8f8ff"
    DARK      = "#000d14"
    BAR_BG    = "#011520"


def qcol(h: str, a: int = 255) -> QColor:
    c = QColor(h); c.setAlpha(a); return c


def _setup_devanagari_fonts() -> None:
    """Fix `qt.text.font.db: OpenType support missing ... script 11` noise.

    Script 11 = Devanagari. Poora UI "Courier New" me hai jisme Devanagari
    glyphs/shaping nahi — Hindi log/typing pe Qt har fallback font
    (Tahoma, Arial, Segoe UI Emoji...) try karke har ek pe warning deta hai.
    Fix: Devanagari-capable font ko substitution banao (glyphs sahi render
    honge) + us category ki warning hide karo (bची fallback noise band).
    """
    try:
        QLoggingCategory.setFilterRules("qt.text.font.db=false")
    except Exception:
        pass
    try:
        os.environ.setdefault("QT_LOGGING_RULES", "qt.text.font.db=false")
    except Exception:
        pass
    try:
        if _OS == "Windows":
            target = "Nirmala UI"  # Windows ka Devanagari UI font
        elif _OS == "Darwin":
            target = "Devanagari MT"
        else:
            target = "Noto Sans Devanagari"
        fams = set(QFontDatabase.families())
        if target not in fams:
            for alt in ("Nirmala UI", "Mangal", "Kokila", "Noto Sans Devanagari",
                        "Lohit Devanagari", "Devanagari MT", "Segoe UI"):
                if alt in fams:
                    target = alt
                    break
        for src in ("Courier New", "Tahoma", "Arial", "MS UI Gothic", "SimSun",
                    "Segoe UI Emoji", "Segoe UI Symbol", "Consolas"):
            try:
                QFont.insertSubstitution(src, target)
            except Exception:
                pass
    except Exception:
        pass


class _SysMetrics:
    def __init__(self):
        self.cpu  = 0.0
        self.mem  = 0.0
        self.net  = 0.0   
        self.gpu  = -1.0  
        self.tmp  = -1.0  
        self._lock = threading.Lock()
        self._last_net = psutil.net_io_counters()
        self._last_net_t = time.time()
        self._running = True
        t = threading.Thread(target=self._loop, daemon=True)
        t.start()

    def _loop(self):
        while self._running:
            try:
                self._update()
            except Exception:
                pass
            time.sleep(1.5)

    def _update(self):
        cpu = psutil.cpu_percent(interval=None)
        mem = psutil.virtual_memory().percent

        nc  = psutil.net_io_counters()
        now = time.time()
        dt  = now - self._last_net_t
        if dt > 0:
            sent = (nc.bytes_sent - self._last_net.bytes_sent) / dt
            recv = (nc.bytes_recv - self._last_net.bytes_recv) / dt
            net  = (sent + recv) / (1024 * 1024)
        else:
            net = 0.0
        self._last_net   = nc
        self._last_net_t = now

        gpu = self._get_gpu()

        tmp = self._get_temp()

        with self._lock:
            self.cpu = cpu
            self.mem = mem
            self.net = net
            self.gpu = gpu
            self.tmp = tmp

    def _get_gpu(self) -> float:
        # NVIDIA
        try:
            r = subprocess.run(
                ["nvidia-smi", "--query-gpu=utilization.gpu",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=2
            )
            if r.returncode == 0:
                vals = [float(v.strip()) for v in r.stdout.strip().split("\n") if v.strip()]
                if vals:
                    return sum(vals) / len(vals)
        except Exception:
            pass

        # AMD (Linux)
        if _OS == "Linux":
            try:
                r = subprocess.run(
                    ["rocm-smi", "--showuse", "--csv"],
                    capture_output=True, text=True, timeout=2
                )
                if r.returncode == 0:
                    for line in r.stdout.strip().split("\n"):
                        parts = line.split(",")
                        if len(parts) >= 2:
                            try:
                                return float(parts[1].strip().replace("%", ""))
                            except ValueError:
                                pass
            except Exception:
                pass

            # Intel GPU (Linux)
            try:
                r = subprocess.run(
                    ["intel_gpu_top", "-J", "-s", "500"],
                    capture_output=True, text=True, timeout=1
                )
                if r.returncode == 0 and "Render/3D" in r.stdout:
                    import re
                    m = re.search(r'"busy":\s*([\d.]+)', r.stdout)
                    if m:
                        return float(m.group(1))
            except Exception:
                pass

        # macOS — powermetrics (GPU Engine)
        if _OS == "Darwin":
            try:
                r = subprocess.run(
                    ["sudo", "-n", "powermetrics", "-n", "1", "-i", "500",
                     "--samplers", "gpu_power"],
                    capture_output=True, text=True, timeout=2
                )
                if r.returncode == 0 and "GPU" in r.stdout:
                    import re
                    m = re.search(r'GPU\s+Active:\s+([\d.]+)%', r.stdout)
                    if m:
                        return float(m.group(1))
            except Exception:
                pass

        return -1.0

    def _get_temp(self) -> float:
        try:
            temps = psutil.sensors_temperatures()
            candidates = ["coretemp", "k10temp", "cpu_thermal", "acpitz",
                          "cpu-thermal", "zenpower", "it8688"]
            for name in candidates:
                if name in temps:
                    entries = temps[name]
                    if entries:
                        return entries[0].current
            for entries in temps.values():
                if entries:
                    return entries[0].current
        except Exception:
            pass
        if _OS == "Darwin":
            try:
                r = subprocess.run(
                    ["osx-cpu-temp"], capture_output=True, text=True, timeout=2
                )
                if r.returncode == 0:
                    import re
                    m = re.search(r"([\d.]+)", r.stdout)
                    if m:
                        return float(m.group(1))
            except Exception:
                pass

        if _OS == "Windows":
            try:
                r = subprocess.run(
                    ["powershell", "-Command",
                     "(Get-WmiObject MSAcpi_ThermalZoneTemperature -Namespace root/wmi).CurrentTemperature"],
                    capture_output=True, text=True, timeout=3
                )
                if r.returncode == 0 and r.stdout.strip():
                    raw = float(r.stdout.strip().split("\n")[0])
                    return (raw / 10.0) - 273.15
            except Exception:
                pass

        return -1.0

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "cpu": self.cpu,
                "mem": self.mem,
                "net": self.net,
                "gpu": self.gpu,
                "tmp": self.tmp,
            }


_metrics = _SysMetrics()

class HudCanvas(QWidget):
    def __init__(self, face_path: str, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setMinimumSize(300, 300)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self.muted    = False
        self.speaking = False
        self.state    = "INITIALISING"

        self._tick       = 0
        self._scale      = 1.0
        self._tgt_scale  = 1.0
        self._halo       = 55.0
        self._tgt_halo   = 55.0
        self._last_t     = time.time()
        self._scan       = 0.0
        self._scan2      = 180.0
        self._rings      = [0.0, 120.0, 240.0]
        self._pulses: list[float] = [0.0, 50.0, 100.0]
        self._blink      = True
        self._blink_tick = 0
        self._particles: list[list[float]] = []
        self._face_px: QPixmap | None = None
        self._load_face(face_path)

        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._step)
        self._tmr.start(16)

    def _load_face(self, path: str):
        try:
            from PIL import Image, ImageDraw
            import io
            img = Image.open(path).convert("RGBA")
            sz  = min(img.size)
            img = img.resize((sz, sz), Image.LANCZOS)
            mk  = Image.new("L", (sz, sz), 0)
            ImageDraw.Draw(mk).ellipse((2, 2, sz - 2, sz - 2), fill=255)
            img.putalpha(mk)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            px = QPixmap(); px.loadFromData(buf.getvalue())
            self._face_px = px
        except Exception:
            self._face_px = None

    def _step(self):
        self._tick += 1
        now = time.time()
        if now - self._last_t > (0.12 if self.speaking else 0.5):
            if self.speaking:
                self._tgt_scale = random.uniform(1.06, 1.14)
                self._tgt_halo  = random.uniform(145, 190)
            elif self.muted:
                self._tgt_scale = random.uniform(0.998, 1.002)
                self._tgt_halo  = random.uniform(15, 28)
            else:
                self._tgt_scale = random.uniform(1.001, 1.008)
                self._tgt_halo  = random.uniform(48, 68)
            self._last_t = now

        sp = 0.38 if self.speaking else 0.15
        self._scale += (self._tgt_scale - self._scale) * sp
        self._halo  += (self._tgt_halo  - self._halo)  * sp

        speeds = [1.3, -0.9, 2.0] if self.speaking else [0.55, -0.35, 0.9]
        for i, spd in enumerate(speeds):
            self._rings[i] = (self._rings[i] + spd) % 360

        self._scan  = (self._scan  + (3.0 if self.speaking else 1.3)) % 360
        self._scan2 = (self._scan2 + (-2.0 if self.speaking else -0.75)) % 360

        fw  = min(self.width(), self.height())
        lim = fw * 0.74
        spd = 4.2 if self.speaking else 2.0
        self._pulses = [r + spd for r in self._pulses if r + spd < lim]
        if len(self._pulses) < 3 and random.random() < (0.07 if self.speaking else 0.025):
            self._pulses.append(0.0)

        if self.speaking and random.random() < 0.28:
            cx, cy = self.width() / 2, self.height() / 2
            ang = random.uniform(0, 2 * math.pi)
            r_s = fw * 0.28
            self._particles.append([
                cx + math.cos(ang) * r_s, cy + math.sin(ang) * r_s,
                math.cos(ang) * random.uniform(0.9, 2.4),
                math.sin(ang) * random.uniform(0.9, 2.4) - 0.4, 1.0,
            ])
        self._particles = [
            [p[0]+p[2], p[1]+p[3], p[2]*0.97, p[3]*0.97, p[4]-0.028]
            for p in self._particles if p[4] > 0
        ]

        self._blink_tick += 1
        if self._blink_tick >= 38:
            self._blink = not self._blink
            self._blink_tick = 0
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), qcol(C.BG))

        W, H = self.width(), self.height()
        cx, cy = W / 2, H / 2
        fw = min(W, H)

        # grid dots
        p.setPen(QPen(qcol(C.PRI_GHO), 1))
        for x in range(0, W, 48):
            for y in range(0, H, 48):
                p.drawPoint(x, y)

        r_face = fw * 0.31

        # halo glow
        for i in range(10):
            r   = r_face * (1.8 - i * 0.08)
            frc = 1.0 - i / 10
            a   = max(0, min(255, int(self._halo * 0.085 * frc)))
            col = qcol(C.MUTED_C if self.muted else C.PRI, a)
            p.setPen(QPen(col, 1.5)); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(cx - r, cy - r, r * 2, r * 2))

        # pulse rings
        for pr in self._pulses:
            a   = max(0, int(230 * (1.0 - pr / (fw * 0.74))))
            col = qcol(C.MUTED_C if self.muted else C.PRI, a)
            p.setPen(QPen(col, 1.5)); p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(cx - pr, cy - pr, pr * 2, pr * 2))

        # spinning arc rings
        for idx, (r_frac, w_r, arc_l, gap) in enumerate(
            [(0.48, 3, 115, 78), (0.40, 2, 78, 55), (0.32, 1, 56, 40)]
        ):
            ring_r = fw * r_frac
            base   = self._rings[idx]
            a_val  = max(0, min(255, int(self._halo * (1.0 - idx * 0.18))))
            col    = qcol(C.MUTED_C if self.muted else C.PRI, a_val)
            p.setPen(QPen(col, w_r)); p.setBrush(Qt.BrushStyle.NoBrush)
            angle = base
            rect  = QRectF(cx - ring_r, cy - ring_r, ring_r * 2, ring_r * 2)
            while angle < base + 360:
                p.drawArc(rect, int(angle * 16), int(arc_l * 16))
                angle += arc_l + gap

        # scanners
        sr = fw * 0.50
        sa = min(255, int(self._halo * 1.5))
        ex = 75 if self.speaking else 44
        p.setPen(QPen(qcol(C.MUTED_C if self.muted else C.PRI, sa), 2.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        srect = QRectF(cx - sr, cy - sr, sr * 2, sr * 2)
        p.drawArc(srect, int(self._scan * 16), int(ex * 16))
        p.setPen(QPen(qcol(C.ACC, sa // 2), 1.5))
        p.drawArc(srect, int(self._scan2 * 16), int(ex * 16))

        # tick marks
        t_out, t_in = fw * 0.497, fw * 0.474
        p.setPen(QPen(qcol(C.PRI, 140), 1))
        for deg in range(0, 360, 10):
            rad = math.radians(deg)
            inn = t_in if deg % 30 == 0 else t_in + 6
            p.drawLine(
                QPointF(cx + t_out * math.cos(rad), cy - t_out * math.sin(rad)),
                QPointF(cx + inn  * math.cos(rad), cy - inn  * math.sin(rad)),
            )

        # crosshair
        ch_r, gap_h = fw * 0.51, fw * 0.16
        p.setPen(QPen(qcol(C.PRI, int(self._halo * 0.5)), 1))
        p.drawLine(QPointF(cx - ch_r, cy), QPointF(cx - gap_h, cy))
        p.drawLine(QPointF(cx + gap_h, cy), QPointF(cx + ch_r, cy))
        p.drawLine(QPointF(cx, cy - ch_r), QPointF(cx, cy - gap_h))
        p.drawLine(QPointF(cx, cy + gap_h), QPointF(cx, cy + ch_r))

        # corner brackets
        bl = 24
        bc = qcol(C.PRI, 210)
        hl, hr = cx - fw // 2, cx + fw // 2
        ht, hb = cy - fw // 2, cy + fw // 2
        p.setPen(QPen(bc, 2))
        for bx, by, dx, dy in [(hl,ht,1,1),(hr,ht,-1,1),(hl,hb,1,-1),(hr,hb,-1,-1)]:
            p.drawLine(QPointF(bx, by), QPointF(bx + dx * bl, by))
            p.drawLine(QPointF(bx, by), QPointF(bx, by + dy * bl))

        # face
        if self._face_px:
            fsz    = int(fw * 0.62 * self._scale)
            scaled = self._face_px.scaled(
                fsz, fsz,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            p.drawPixmap(int(cx - fsz / 2), int(cy - fsz / 2), scaled)
        else:
            orb_r = int(fw * 0.27 * self._scale)
            oc    = (200, 0, 50) if self.muted else (0, 60, 110)
            for i in range(8, 0, -1):
                r2  = int(orb_r * i / 8)
                frc = i / 8
                a   = max(0, min(255, int(self._halo * 1.1 * frc)))
                p.setBrush(QBrush(QColor(int(oc[0]*frc), int(oc[1]*frc), int(oc[2]*frc), a)))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(QRectF(cx - r2, cy - r2, r2 * 2, r2 * 2))
            p.setPen(QPen(qcol(C.PRI, min(255, int(self._halo * 2))), 1))
            p.setFont(QFont("Courier New", 13, QFont.Weight.Bold))
            p.drawText(QRectF(cx - 80, cy - 14, 160, 28),
                       Qt.AlignmentFlag.AlignCenter, "R.E.Y.A")

        # particles
        for pt in self._particles:
            a = max(0, min(255, int(pt[4] * 255)))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(qcol(C.PRI, a)))
            p.drawEllipse(QPointF(pt[0], pt[1]), 2.5, 2.5)

        # status text
        sy = cy + fw * 0.40
        if self.muted:
            txt, col = "⊘  MUTED",     qcol(C.MUTED_C)
        elif self.speaking:
            txt, col = "●  SPEAKING",  qcol(C.ACC)
        elif self.state == "THINKING":
            sym = "◈" if self._blink else "◇"
            txt, col = f"{sym}  THINKING",   qcol(C.ACC2)
        elif self.state == "PROCESSING":
            sym = "▷" if self._blink else "▶"
            txt, col = f"{sym}  PROCESSING", qcol(C.ACC2)
        elif self.state == "LISTENING":
            sym = "●" if self._blink else "○"
            txt, col = f"{sym}  LISTENING",  qcol(C.GREEN)
        else:
            sym = "●" if self._blink else "○"
            txt, col = f"{sym}  {self.state}", qcol(C.PRI)

        p.setPen(QPen(col, 1))
        p.setFont(QFont("Courier New", 11, QFont.Weight.Bold))
        p.drawText(QRectF(0, sy, W, 26), Qt.AlignmentFlag.AlignCenter, txt)

        # waveform
        wy = sy + 30
        N, bw = 36, 8
        wx0 = (W - N * bw) / 2
        for i in range(N):
            if self.muted:
                hgt, cl = 2, qcol(C.MUTED_C)
            elif self.speaking:
                hgt = random.randint(3, 20)
                cl  = qcol(C.PRI) if hgt > 12 else qcol(C.PRI_DIM)
            else:
                hgt = int(3 + 2 * math.sin(self._tick * 0.09 + i * 0.6))
                cl  = qcol(C.BORDER_B)
            p.fillRect(QRectF(wx0 + i * bw, wy + 20 - hgt, bw - 1, hgt), cl)

class MetricBar(QWidget):

    def __init__(self, label: str, color: str = C.PRI, parent=None):
        super().__init__(parent)
        self._label = label
        self._color = color
        self._value = 0.0       # 0–100
        self._text  = "--"
        self.setFixedHeight(38)
        self.setMinimumWidth(80)

    def set_value(self, pct: float, text: str):
        self._value = max(0.0, min(100.0, pct))
        self._text  = text
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()

        p.setBrush(QBrush(qcol(C.PANEL2)))
        p.setPen(QPen(qcol(C.BORDER_A), 1))
        p.drawRoundedRect(QRectF(1, 1, W - 2, H - 2), 4, 4)

        bar_h   = 4
        bar_y   = H - bar_h - 5
        bar_w   = W - 12
        bar_x   = 6
        fill_w  = int(bar_w * self._value / 100)

        p.setBrush(QBrush(qcol(C.BAR_BG)))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, bar_h), 2, 2)

        if self._value > 85:
            bar_col = qcol(C.RED)
        elif self._value > 65:
            bar_col = qcol(C.ACC)
        else:
            bar_col = qcol(self._color)

        if fill_w > 0:
            p.setBrush(QBrush(bar_col))
            p.drawRoundedRect(QRectF(bar_x, bar_y, fill_w, bar_h), 2, 2)

        p.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        p.setPen(QPen(qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(8, 5, 50, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._label)

        p.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        p.setPen(QPen(bar_col if self._text != "--" else qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(0, 4, W - 6, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self._text)

class LogWidget(QTextEdit):
    _sig = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFont(QFont("Courier New", 9))
        self.setStyleSheet(f"""
            QTextEdit {{
                background: {C.PANEL};
                color: {C.TEXT};
                border: 1px solid {C.BORDER};
                border-radius: 4px;
                padding: 6px;
                selection-background-color: {C.PRI_GHO};
            }}
            QScrollBar:vertical {{
                background: {C.BG};
                width: 8px;
                border: none;
            }}
            QScrollBar::handle:vertical {{
                background: {C.BORDER_B};
                border-radius: 4px;
                min-height: 20px;
            }}
        """)
        self._queue: list[str] = []
        self._typing  = False
        self._text    = ""
        self._pos     = 0
        self._tag     = "sys"
        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._step)
        self._sig.connect(self._enqueue)

    def append_log(self, text: str):
        self._sig.emit(text)

    def _enqueue(self, text: str):
        self._queue.append(text)
        if not self._typing:
            self._next()

    def _next(self):
        if not self._queue:
            self._typing = False
            return
        self._typing = True
        self._text   = self._queue.pop(0)
        self._pos    = 0
        tl = self._text.lower()
        if   tl.startswith("you:"):    self._tag = "you"
        elif tl.startswith("reya:"): self._tag = "ai"
        elif tl.startswith("file:"):   self._tag = "file"
        elif "err" in tl:              self._tag = "err"
        else:                          self._tag = "sys"
        self._tmr.start(6)

    def _step(self):
        if self._pos < len(self._text):
            ch  = self._text[self._pos]
            cur = self.textCursor()
            fmt = cur.charFormat()
            col = {
                "you":  qcol(C.WHITE),
                "ai":   qcol(C.PRI),
                "err":  qcol(C.RED),
                "file": qcol(C.GREEN),
                "sys":  qcol(C.ACC2),
            }.get(self._tag, qcol(C.TEXT))
            fmt.setForeground(QBrush(col))
            cur.movePosition(cur.MoveOperation.End)
            cur.insertText(ch, fmt)
            self.setTextCursor(cur)
            self.ensureCursorVisible()
            self._pos += 1
        else:
            self._tmr.stop()
            cur = self.textCursor()
            cur.movePosition(cur.MoveOperation.End)
            cur.insertText("\n")
            self.setTextCursor(cur)
            self.ensureCursorVisible()
            QTimer.singleShot(20, self._next)

_FILE_ICONS = {
    "image":   ("🖼", "#00d4ff"), "video":   ("🎬", "#ff6b00"),
    "audio":   ("🎵", "#cc44ff"), "pdf":     ("📄", "#ff4444"),
    "word":    ("📝", "#4488ff"), "excel":   ("📊", "#44bb44"),
    "code":    ("💻", "#ffcc00"), "archive": ("📦", "#ff8844"),
    "pptx":    ("📊", "#ff6622"), "text":    ("📃", "#aaaaaa"),
    "data":    ("🔧", "#88ddff"), "unknown": ("📎", "#888888"),
}
_EXT_TO_CAT = {
    **dict.fromkeys(["jpg","jpeg","png","gif","webp","bmp","tiff","svg","ico"], "image"),
    **dict.fromkeys(["mp4","avi","mov","mkv","wmv","flv","webm","m4v"],         "video"),
    **dict.fromkeys(["mp3","wav","ogg","m4a","aac","flac","wma","opus"],        "audio"),
    **dict.fromkeys(["pdf"],                                                     "pdf"),
    **dict.fromkeys(["doc","docx"],                                              "word"),
    **dict.fromkeys(["xls","xlsx","ods"],                                        "excel"),
    **dict.fromkeys(["ppt","pptx"],                                              "pptx"),
    **dict.fromkeys(["py","js","ts","jsx","tsx","html","css","java","c","cpp",
                     "cs","go","rs","rb","php","swift","kt","sh","sql","lua"],   "code"),
    **dict.fromkeys(["zip","rar","tar","gz","7z","bz2","xz"],                   "archive"),
    **dict.fromkeys(["txt","md","rst","log"],                                    "text"),
    **dict.fromkeys(["csv","tsv","json","xml"],                                  "data"),
}

def _file_category(path: Path) -> str:
    return _EXT_TO_CAT.get(path.suffix.lower().lstrip("."), "unknown")

def _fmt_size(size: int) -> str:
    if   size < 1024:    return f"{size} B"
    elif size < 1024**2: return f"{size/1024:.1f} KB"
    elif size < 1024**3: return f"{size/1024**2:.1f} MB"
    else:                return f"{size/1024**3:.1f} GB"


class FileDropZone(QWidget):
    file_selected = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(100)
        self._current_file: str | None = None
        self._hovering  = False
        self._drag_over = False
        self._dash_offset = 0.0
        self._anim_tmr = QTimer(self)
        self._anim_tmr.timeout.connect(self._animate)
        self._anim_tmr.start(40)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._canvas = _DropCanvas(self)
        layout.addWidget(self._canvas)

    def _animate(self):
        self._dash_offset = (self._dash_offset + 0.8) % 20
        self._canvas.update()

    def dragEnterEvent(self, e: QDragEnterEvent):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._drag_over = True; self._canvas.update()

    def dragLeaveEvent(self, e):
        self._drag_over = False; self._canvas.update()

    def dropEvent(self, e: QDropEvent):
        self._drag_over = False
        urls = e.mimeData().urls()
        if urls:
            path = urls[0].toLocalFile()
            if Path(path).is_file():
                self._set_file(path)
        self._canvas.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._browse()

    def enterEvent(self, e):
        self._hovering = True; self._canvas.update()

    def leaveEvent(self, e):
        self._hovering = False; self._canvas.update()

    def current_file(self) -> str | None:
        return self._current_file

    def clear_file(self):
        self._current_file = None; self._canvas.update()

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select a file for Reya", str(Path.home()),
            "All Files (*.*);;"
            "Images (*.jpg *.jpeg *.png *.gif *.webp *.bmp *.svg);;"
            "Documents (*.pdf *.docx *.txt *.md *.pptx);;"
            "Data (*.csv *.xlsx *.json *.xml);;"
            "Code (*.py *.js *.ts *.html *.css *.java *.cpp *.go);;"
            "Audio (*.mp3 *.wav *.ogg *.m4a *.aac *.flac);;"
            "Video (*.mp4 *.avi *.mov *.mkv *.wmv *.webm);;"
            "Archives (*.zip *.rar *.tar *.gz *.7z)",
        )
        if path:
            self._set_file(path)

    def _set_file(self, path: str):
        self._current_file = path
        self._canvas.update()
        self.file_selected.emit(path)


class _DropCanvas(QWidget):
    def __init__(self, zone: FileDropZone):
        super().__init__(zone)
        self._z = zone

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        z    = self._z
        W, H = self.width(), self.height()
        pad  = 6
        rect = QRectF(pad, pad, W - pad * 2, H - pad * 2)

        bg_col = qcol("#001a24" if z._drag_over else ("#001218" if z._hovering else C.PANEL))
        p.setBrush(QBrush(bg_col)); p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(rect, 6, 6)

        if z._current_file:   border_col = qcol(C.GREEN, 200)
        elif z._drag_over:    border_col = qcol(C.PRI, 230)
        elif z._hovering:     border_col = qcol(C.BORDER_B, 200)
        else:                 border_col = qcol(C.BORDER, 160)

        pen = QPen(border_col, 1.5, Qt.PenStyle.DashLine)
        pen.setDashOffset(z._dash_offset)
        p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, 6, 6)

        if z._current_file:   self._paint_file(p, W, H)
        elif z._drag_over:    self._paint_drag_over(p, W, H)
        else:                 self._paint_idle(p, W, H, z._hovering)

    def _paint_idle(self, p, W, H, hover):
        cx, cy = W / 2, H / 2
        col = qcol(C.PRI_DIM if not hover else C.PRI)
        p.setPen(QPen(col, 2)); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(cx, cy - 14), QPointF(cx, cy + 4))
        p.drawLine(QPointF(cx - 8, cy - 6), QPointF(cx, cy - 14))
        p.drawLine(QPointF(cx + 8, cy - 6), QPointF(cx, cy - 14))
        p.drawLine(QPointF(cx - 14, cy + 4), QPointF(cx + 14, cy + 4))
        p.setFont(QFont("Courier New", 8))
        p.setPen(QPen(qcol(C.PRI_DIM if not hover else C.TEXT), 1))
        p.drawText(QRectF(0, cy + 8, W, 16), Qt.AlignmentFlag.AlignCenter,
                   "Drop file here  or  Click to Browse")
        p.setFont(QFont("Courier New", 7))
        p.setPen(QPen(qcol("#1a4a5a"), 1))
        p.drawText(QRectF(0, cy + 24, W, 14), Qt.AlignmentFlag.AlignCenter,
                   "Images · Video · Audio · PDF · Docs · Code · Data")

    def _paint_drag_over(self, p, W, H):
        cx, cy = W / 2, H / 2
        p.setFont(QFont("Courier New", 20))
        p.setPen(QPen(qcol(C.PRI), 1))
        p.drawText(QRectF(0, cy - 24, W, 32), Qt.AlignmentFlag.AlignCenter, "⬇")
        p.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        p.setPen(QPen(qcol(C.PRI), 1))
        p.drawText(QRectF(0, cy + 12, W, 16), Qt.AlignmentFlag.AlignCenter, "Release to load")

    def _paint_file(self, p, W, H):
        path = Path(self._z._current_file)
        cat  = _file_category(path)
        icon, icon_col = _FILE_ICONS.get(cat, _FILE_ICONS["unknown"])
        size_str = _fmt_size(path.stat().st_size)
        ext_str  = path.suffix.upper().lstrip(".") or "FILE"

        block_x, block_w = 10, 60
        p.setFont(QFont("Segoe UI Emoji", 22) if _OS == "Windows" else QFont("Arial", 22))
        p.setPen(QPen(qcol(icon_col), 1))
        p.drawText(QRectF(block_x, 0, block_w, H), Qt.AlignmentFlag.AlignCenter, icon)

        tx = block_x + block_w + 6
        tw = W - tx - 38

        p.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        p.setPen(QPen(qcol(C.WHITE), 1))
        name = path.name if len(path.name) <= 34 else path.name[:31] + "..."
        p.drawText(QRectF(tx, H * 0.18, tw, 16),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name)

        p.setFont(QFont("Courier New", 7))
        p.setPen(QPen(qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(tx, H * 0.18 + 18, tw, 14),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   f"{ext_str}  ·  {size_str}")

        p.setFont(QFont("Courier New", 6))
        p.setPen(QPen(qcol("#1e5c6a"), 1))
        par = str(path.parent)
        if len(par) > 42: par = "…" + par[-41:]
        p.drawText(QRectF(tx, H * 0.18 + 34, tw, 12),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, par)

        p.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        p.setPen(QPen(qcol(C.RED, 180), 1))
        p.drawText(QRectF(W - 34, 0, 28, H), Qt.AlignmentFlag.AlignCenter, "✕")

    def mousePressEvent(self, e):
        z = self._z
        if z._current_file and e.pos().x() > self.width() - 34:
            z.clear_file()
        else:
            z.mousePressEvent(e)


class SetupOverlay(QWidget):
    done = pyqtSignal(str, str, str, str, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            SetupOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)

        detected = {"darwin": "mac", "windows": "windows"}.get(
            _OS.lower(), "linux"
        )
        self._sel_os = detected

        layout = QVBoxLayout(self)
        layout.setContentsMargins(30, 22, 30, 22)
        layout.setSpacing(8)

        def _lbl(txt, font_size=9, bold=False, color=C.PRI,
                 align=Qt.AlignmentFlag.AlignCenter):
            w = QLabel(txt)
            w.setAlignment(align)
            w.setFont(QFont("Courier New", font_size,
                            QFont.Weight.Bold if bold else QFont.Weight.Normal))
            w.setStyleSheet(f"color: {color}; background: transparent;")
            return w

        layout.addWidget(_lbl("◈  INITIALISATION REQUIRED", 13, True))
        layout.addWidget(_lbl("Configure R.E.Y.A. before first boot.", 9, color=C.PRI_DIM))
        layout.addSpacing(6)

        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER};"); layout.addWidget(sep)
        layout.addSpacing(4)

        layout.addWidget(_lbl("GEMINI API KEY", 8, color=C.TEXT_DIM,
                               align=Qt.AlignmentFlag.AlignLeft))
        self._key_input = QLineEdit()
        self._key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self._key_input.setPlaceholderText("AIza…")
        self._key_input.setFont(QFont("Courier New", 10))
        self._key_input.setFixedHeight(32)
        self._key_input.setStyleSheet(f"""
            QLineEdit {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.PRI}; }}
        """)
        layout.addWidget(self._key_input)
        layout.addSpacing(8)

        layout.addWidget(_lbl("LLM BASE URL (OpenAI-compatible)", 8, color=C.TEXT_DIM,
                       align=Qt.AlignmentFlag.AlignLeft))
        self._base_url_input = QLineEdit()
        self._base_url_input.setPlaceholderText("https://api.openai.com/v1")
        self._base_url_input.setFont(QFont("Courier New", 10))
        self._base_url_input.setFixedHeight(32)
        self._base_url_input.setStyleSheet(f"""
            QLineEdit {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.ACC2}; }}
        """)
        layout.addWidget(self._base_url_input)
        layout.addSpacing(8)

        layout.addWidget(_lbl("LLM API KEY", 8, color=C.TEXT_DIM,
                       align=Qt.AlignmentFlag.AlignLeft))
        self._or_input = QLineEdit()
        self._or_input.setEchoMode(QLineEdit.EchoMode.Password)
        self._or_input.setPlaceholderText("sk-…")
        self._or_input.setFont(QFont("Courier New", 10))
        self._or_input.setFixedHeight(32)
        self._or_input.setStyleSheet(f"""
            QLineEdit {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.ACC2}; }}
        """)
        layout.addWidget(self._or_input)
        layout.addSpacing(8)

        layout.addWidget(_lbl("LLM MODEL ID", 8, color=C.TEXT_DIM,
                       align=Qt.AlignmentFlag.AlignLeft))
        self._model_input = QLineEdit()
        self._model_input.setPlaceholderText("gpt-4o-mini")
        self._model_input.setFont(QFont("Courier New", 10))
        self._model_input.setFixedHeight(32)
        self._model_input.setStyleSheet(f"""
            QLineEdit {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.ACC2}; }}
        """)
        layout.addWidget(self._model_input)
        layout.addSpacing(8)

        layout.addWidget(_lbl("LLM MODEL NAME (optional)", 8, color=C.TEXT_DIM,
                       align=Qt.AlignmentFlag.AlignLeft))
        self._model_name_input = QLineEdit()
        self._model_name_input.setPlaceholderText("My Model (defaults to ID)")
        self._model_name_input.setFont(QFont("Courier New", 10))
        self._model_name_input.setFixedHeight(32)
        self._model_name_input.setStyleSheet(f"""
            QLineEdit {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.ACC2}; }}
        """)
        layout.addWidget(self._model_name_input)

        layout.addSpacing(12)

        sep2 = QFrame(); sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet(f"color: {C.BORDER};"); layout.addWidget(sep2)
        layout.addSpacing(4)

        layout.addWidget(_lbl("OPERATING SYSTEM", 8, color=C.TEXT_DIM,
                               align=Qt.AlignmentFlag.AlignLeft))
        det_name = {"windows": "Windows", "mac": "macOS", "linux": "Linux"}[detected]
        layout.addWidget(_lbl(f"Auto-detected: {det_name}", 8, color=C.ACC2,
                               align=Qt.AlignmentFlag.AlignLeft))

        os_row = QHBoxLayout(); os_row.setSpacing(6)
        self._os_btns: dict[str, QPushButton] = {}
        for key, label in [("windows","⊞  Windows"),("mac","  macOS"),("linux","🐧  Linux")]:
            btn = QPushButton(label)
            btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
            btn.setFixedHeight(32)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _, k=key: self._sel(k))
            os_row.addWidget(btn)
            self._os_btns[key] = btn
        layout.addLayout(os_row)
        self._sel(detected)
        layout.addSpacing(12)

        init_btn = QPushButton("▸  INITIALISE SYSTEMS")
        init_btn.setFont(QFont("Courier New", 10, QFont.Weight.Bold))
        init_btn.setFixedHeight(36)
        init_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        init_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{
                background: {C.PRI_GHO}; border: 1px solid {C.PRI};
            }}
        """)
        init_btn.clicked.connect(self._submit)
        layout.addWidget(init_btn)

    def _sel(self, key: str):
        self._sel_os = key
        pal = {"windows":(C.PRI,"#001a22"),"mac":(C.ACC2,"#1a1400"),"linux":(C.GREEN,"#001a0d")}
        for k, btn in self._os_btns.items():
            if k == key:
                fg, bg = pal[k]
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: {fg}; color: {bg};
                        border: none; border-radius: 3px; font-weight: bold;
                    }}
                """)
            else:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: #000d12; color: {C.TEXT_DIM};
                        border: 1px solid {C.BORDER}; border-radius: 3px;
                    }}
                    QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
                """)

    def _submit(self):
        key = self._key_input.text().strip()
        base_url = self._base_url_input.text().strip().rstrip("/")
        or_key = self._or_input.text().strip()
        model_id = self._model_input.text().strip()
        model_name = self._model_name_input.text().strip() or model_id
        if not key:
            self._key_input.setStyleSheet(
                self._key_input.styleSheet() +
                f" QLineEdit {{ border: 1px solid {C.RED}; }}"
            )
            return
        if not base_url:
            self._base_url_input.setStyleSheet(
                self._base_url_input.styleSheet() +
                f" QLineEdit {{ border: 1px solid {C.RED}; }}"
            )
            return
        if not or_key:
            self._or_input.setStyleSheet(
                self._or_input.styleSheet() +
                f" QLineEdit {{ border: 1px solid {C.RED}; }}"
            )
            return
        if not model_id:
            self._model_input.setStyleSheet(
                self._model_input.styleSheet() +
                f" QLineEdit {{ border: 1px solid {C.RED}; }}"
            )
            return
        self.done.emit(key, base_url, or_key, model_id, model_name, self._sel_os)


class MainWindow(QMainWindow):
    _log_sig   = pyqtSignal(str)
    _state_sig = pyqtSignal(str)

    def __init__(self, face_path: str):
        super().__init__()
        self.setWindowTitle("Reya")
        self.setMinimumSize(_MIN_W, _MIN_H)
        self.resize(_DEFAULT_W, _DEFAULT_H)

        screen = QApplication.primaryScreen().availableGeometry()
        self.move(
            (screen.width()  - _DEFAULT_W) // 2,
            (screen.height() - _DEFAULT_H) // 2,
        )

        self.on_text_command  = None
        self.on_voice_changed = None  # main.py sets this → instant reconnect on voice switch
        self._muted           = False
        self._current_file: str | None = None

        self.setAcceptDrops(True)

        central = QWidget()
        central.setStyleSheet(f"background: {C.BG};")
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_header())

        # ---- CENTRE: big HUD orb (jaisa tha vaisa) ----
        self.hud = HudCanvas(face_path)
        self.hud.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        root.addWidget(self.hud, stretch=1)

        # ---- slim metrics strip (horizontal) ----
        root.addWidget(self._build_metrics_strip())

        # ---- activity log (collapsible, centre-bottom) ----
        root.addWidget(self._build_log_panel())

        # ---- selected-file chip row ----
        self._file_chip = QWidget()
        self._file_chip.setStyleSheet(f"background: {C.BG};")
        chip_lay = QHBoxLayout(self._file_chip)
        chip_lay.setContentsMargins(12, 0, 12, 0)
        chip_lay.setSpacing(6)
        self._file_hint = QLabel("No file loaded")
        self._file_hint.setFont(QFont("Courier New", 7))
        self._file_hint.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._file_hint.setWordWrap(True)
        chip_lay.addWidget(self._file_hint, stretch=1)
        self._file_clear_btn = QPushButton("✕ clear")
        self._file_clear_btn.setFixedSize(70, 22)
        self._file_clear_btn.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        self._file_clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._file_clear_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.RED};
                border: 1px solid {C.RED}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: #1a050a; }}
        """)
        self._file_clear_btn.clicked.connect(self._clear_file)
        chip_lay.addWidget(self._file_clear_btn)
        self._file_chip.setVisible(False)
        root.addWidget(self._file_chip)

        # ---- bottom command bar ----
        root.addWidget(self._build_bottom_bar())
        root.addWidget(self._build_footer())

        # ---- left-corner settings drawer (overlay) ----
        self._settings_open = False
        self._drawer = self._build_settings_drawer(central)
        self._drawer.setVisible(False)

        self._clock_tmr = QTimer(self)
        self._clock_tmr.timeout.connect(self._tick_clock)
        self._clock_tmr.start(1000)
        self._tick_clock()

        # Metrik güncelleme timer'ı
        self._metric_tmr = QTimer(self)
        self._metric_tmr.timeout.connect(self._update_metrics)
        self._metric_tmr.start(2000)
        self._update_metrics()

        self._log_sig.connect(self._log.append_log)
        self._state_sig.connect(self._apply_state)

        self._overlay: SetupOverlay | None = None
        self._ready = self._check_config()
        if not self._ready:
            self._show_setup()

        sc_mute = QShortcut(QKeySequence("F4"), self)
        sc_mute.activated.connect(self._toggle_mute)
        sc_full = QShortcut(QKeySequence("F11"), self)
        sc_full.activated.connect(self._toggle_fullscreen)

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        cw = self.centralWidget()
        if self._overlay and self._overlay.isVisible():
            ow, oh = 460, 620
            self._overlay.setGeometry(
                (cw.width()  - ow) // 2,
                (cw.height() - oh) // 2,
                ow, oh,
            )
        if hasattr(self, "_drawer") and self._drawer.isVisible():
            self._drawer.setGeometry(0, 0, min(380, cw.width()), cw.height())

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        urls = e.mimeData().urls()
        if urls:
            path = urls[0].toLocalFile()
            if path and Path(path).is_file():
                self._on_file_selected(path)

    def _update_metrics(self):
        snap = _metrics.snapshot()

        # CPU
        cpu = snap["cpu"]
        self._bar_cpu.set_value(cpu, f"{cpu:.0f}%")

        # MEM
        mem = snap["mem"]
        self._bar_mem.set_value(mem, f"{mem:.0f}%")

        # NET
        net = snap["net"]
        if net < 1.0:
            net_str = f"{net*1024:.0f}KB/s"
        else:
            net_str = f"{net:.1f}MB/s"
        net_pct = min(100, net * 10)  # 10 MB/s = %100
        self._bar_net.set_value(net_pct, net_str)

        # GPU
        gpu = snap["gpu"]
        if gpu >= 0:
            self._bar_gpu.set_value(gpu, f"{gpu:.0f}%")
        else:
            self._bar_gpu.set_value(0, "N/A")

        # TMP
        tmp = snap["tmp"]
        if tmp >= 0:
            tmp_pct = min(100, (tmp / 100) * 100)
            self._bar_tmp.set_value(tmp_pct, f"{tmp:.0f}°C")
        else:
            self._bar_tmp.set_value(0, "N/A")

        try:
            boot_t  = psutil.boot_time()
            elapsed = time.time() - boot_t
            h = int(elapsed // 3600)
            m = int((elapsed % 3600) // 60)
            if hasattr(self, "_uptime_lbl"):
                self._uptime_lbl.setText(f"UP  {h:02d}:{m:02d}")
        except Exception:
            if hasattr(self, "_uptime_lbl"):
                self._uptime_lbl.setText("UP  --:--")

        try:
            proc_count = len(psutil.pids())
            if hasattr(self, "_proc_lbl"):
                self._proc_lbl.setText(f"PROC  {proc_count}")
        except Exception:
            if hasattr(self, "_proc_lbl"):
                self._proc_lbl.setText("PROC  --")


    def _build_header(self) -> QWidget:
        w = QWidget()
        w.setFixedHeight(54)
        w.setStyleSheet(f"background: {C.DARK}; border-bottom: 1px solid {C.BORDER_B};")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(8, 0, 16, 0)
        lay.setSpacing(8)

        # LEFT-CORNER: settings button
        self._menu_btn = QPushButton("☰")
        self._menu_btn.setFixedSize(36, 36)
        self._menu_btn.setFont(QFont("Courier New", 14, QFont.Weight.Bold))
        self._menu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._menu_btn.setToolTip("Settings  (API · ADB · System)")
        self._menu_btn.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL}; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 4px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
        """)
        self._menu_btn.clicked.connect(self._toggle_settings)
        lay.addWidget(self._menu_btn)

        badge = QLabel("REYA")
        badge.setFont(QFont("Courier New", 8))
        badge.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent;")
        lay.addWidget(badge)
        lay.addStretch()

        mid = QVBoxLayout(); mid.setSpacing(1)
        title = QLabel("R.E.Y.A")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setFont(QFont("Courier New", 17, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        mid.addWidget(title)
        sub = QLabel("Responsive Engine for Your Assistance")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setFont(QFont("Courier New", 7))
        sub.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent;")
        mid.addWidget(sub)
        lay.addLayout(mid)
        lay.addStretch()

        right_col = QVBoxLayout(); right_col.setSpacing(2)
        self._clock_lbl = QLabel("00:00:00")
        self._clock_lbl.setFont(QFont("Courier New", 14, QFont.Weight.Bold))
        self._clock_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        self._clock_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        right_col.addWidget(self._clock_lbl)
        self._date_lbl = QLabel("")
        self._date_lbl.setFont(QFont("Courier New", 7))
        self._date_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        self._date_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        right_col.addWidget(self._date_lbl)
        lay.addLayout(right_col)
        return w

    # ---------- new centre-bottom pieces ----------
    def _build_metrics_strip(self) -> QWidget:
        w = QWidget()
        w.setFixedHeight(52)
        w.setStyleSheet(f"background: {C.DARK}; border-top: 1px solid {C.BORDER};")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(6)
        self._bar_cpu = MetricBar("CPU", C.PRI)
        self._bar_mem = MetricBar("MEM", C.ACC2)
        self._bar_net = MetricBar("NET", C.GREEN)
        self._bar_gpu = MetricBar("GPU", C.ACC)
        self._bar_tmp = MetricBar("TMP", "#ff6688")
        for bar in [self._bar_cpu, self._bar_mem, self._bar_net,
                    self._bar_gpu, self._bar_tmp]:
            lay.addWidget(bar, stretch=1)
        return w

    def _build_log_panel(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet(f"background: {C.BG};")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 4, 10, 2)
        lay.setSpacing(4)
        top = QHBoxLayout(); top.setSpacing(6)
        hdr = QLabel("▸ ACTIVITY LOG")
        hdr.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        top.addWidget(hdr, stretch=1)
        self._log_toggle_btn = QPushButton("hide")
        self._log_toggle_btn.setFixedSize(60, 20)
        self._log_toggle_btn.setFont(QFont("Courier New", 7))
        self._log_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._log_toggle_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border: 1px solid {C.BORDER_B}; }}
        """)
        self._log_toggle_btn.clicked.connect(self._toggle_log)
        top.addWidget(self._log_toggle_btn)
        lay.addLayout(top)
        self._log = LogWidget()
        self._log.setFixedHeight(130)
        lay.addWidget(self._log)
        self._log_panel_body = self._log
        return w

    def _toggle_log(self):
        vis = self._log.isVisible()
        self._log.setVisible(not vis)
        self._log_toggle_btn.setText("show" if vis else "hide")

    def _build_bottom_bar(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet(f"background: {C.DARK}; border-top: 1px solid {C.BORDER};")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)

        attach = QPushButton("📎")
        attach.setFixedSize(36, 32)
        attach.setFont(QFont("Courier New", 12))
        attach.setCursor(Qt.CursorShape.PointingHandCursor)
        attach.setToolTip("Attach file (or drag-drop anywhere)")
        attach.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL}; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 4px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
        """)
        attach.clicked.connect(self._browse_file)
        lay.addWidget(attach)

        self._input = QLineEdit()
        self._input.setPlaceholderText("Reya se kuch pucho ya command do…")
        self._input.setFont(QFont("Courier New", 9))
        self._input.setFixedHeight(32)
        self._input.setStyleSheet(f"""
            QLineEdit {{
                background: #000d14; color: {C.WHITE};
                border: 1px solid {C.BORDER}; border-radius: 4px; padding: 3px 9px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.PRI}; }}
        """)
        self._input.returnPressed.connect(self._send)
        lay.addWidget(self._input, stretch=1)

        send = QPushButton("▸")
        send.setFixedSize(40, 32)
        send.setFont(QFont("Courier New", 12, QFont.Weight.Bold))
        send.setCursor(Qt.CursorShape.PointingHandCursor)
        send.setStyleSheet(f"""
            QPushButton {{
                background: {C.PRI}; color: #001a22;
                border: none; border-radius: 4px; font-weight: bold;
            }}
            QPushButton:hover {{ background: #33ddff; }}
        """)
        send.clicked.connect(self._send)
        lay.addWidget(send)

        self._mute_btn = QPushButton("🎙")
        self._mute_btn.setFixedSize(40, 32)
        self._mute_btn.setFont(QFont("Courier New", 12))
        self._mute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mute_btn.setToolTip("Mute / Unmute  [F4]")
        self._mute_btn.clicked.connect(self._toggle_mute)
        self._style_mute_btn()
        lay.addWidget(self._mute_btn)
        return w

    def _tick_clock(self):
        self._clock_lbl.setText(time.strftime("%H:%M:%S"))
        self._date_lbl.setText(time.strftime("%a %d %b %Y"))

    def _build_left_panel(self) -> QWidget:
        w = QWidget()
        w.setFixedWidth(_LEFT_W)
        w.setStyleSheet(f"background: {C.DARK}; border-right: 1px solid {C.BORDER};")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 10, 8, 10)
        lay.setSpacing(6)

        hdr = QLabel("◈ SYS MONITOR")
        hdr.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent; "
                          f"border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;")
        lay.addWidget(hdr)
        lay.addSpacing(2)

        self._bar_cpu = MetricBar("CPU", C.PRI)
        self._bar_mem = MetricBar("MEM", C.ACC2)
        self._bar_net = MetricBar("NET", C.GREEN)
        self._bar_gpu = MetricBar("GPU", C.ACC)
        self._bar_tmp = MetricBar("TMP", "#ff6688")

        for bar in [self._bar_cpu, self._bar_mem, self._bar_net,
                    self._bar_gpu, self._bar_tmp]:
            lay.addWidget(bar)

        lay.addSpacing(4)

        info_panel = QWidget()
        info_panel.setStyleSheet(
            f"background: {C.PANEL2}; border: 1px solid {C.BORDER}; border-radius: 4px;"
        )
        ip_lay = QVBoxLayout(info_panel)
        ip_lay.setContentsMargins(6, 5, 6, 5)
        ip_lay.setSpacing(3)

        self._uptime_lbl = QLabel("UP  --:--")
        self._uptime_lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._uptime_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent; border: none;")
        ip_lay.addWidget(self._uptime_lbl)

        self._proc_lbl = QLabel("PROC  --")
        self._proc_lbl.setFont(QFont("Courier New", 8))
        self._proc_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent; border: none;")
        ip_lay.addWidget(self._proc_lbl)

        os_name = {"Windows": "WIN", "Darwin": "macOS", "Linux": "LINUX"}.get(_OS, _OS.upper())
        os_lbl = QLabel(f"OS  {os_name}")
        os_lbl.setFont(QFont("Courier New", 8))
        os_lbl.setStyleSheet(f"color: {C.ACC2}; background: transparent; border: none;")
        ip_lay.addWidget(os_lbl)

        lay.addWidget(info_panel)
        lay.addStretch()

        for txt, col in [
            ("AI CORE\nACTIVE",     C.GREEN),
            ("SEC\nCLEARED",        C.PRI),
            ("PROTOCOL\nREYA",   C.TEXT_DIM),
        ]:
            lbl = QLabel(txt)
            lbl.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet(
                f"color: {col}; background: {C.PANEL2};"
                f"border: 1px solid {C.BORDER_A}; border-radius: 3px; padding: 4px;"
            )
            lay.addWidget(lbl)

        return w
    def _build_right_panel(self) -> QWidget:
        w = QWidget()
        w.setFixedWidth(_RIGHT_W)
        w.setStyleSheet(f"background: {C.DARK}; border-left: 1px solid {C.BORDER};")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        def _sec(txt):
            l = QLabel(f"▸ {txt}")
            l.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
            l.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
            return l

        lay.addWidget(_sec("ACTIVITY LOG"))
        self._log = LogWidget()
        lay.addWidget(self._log, stretch=1)

        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        lay.addWidget(_sec("FILE UPLOAD"))
        self._drop_zone = FileDropZone()
        self._drop_zone.file_selected.connect(self._on_file_selected)
        lay.addWidget(self._drop_zone)

        self._file_hint = QLabel("No file loaded — drop or click above to upload")
        self._file_hint.setFont(QFont("Courier New", 7))
        self._file_hint.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._file_hint.setWordWrap(True)
        lay.addWidget(self._file_hint)

        sep_adb = QFrame(); sep_adb.setFrameShape(QFrame.Shape.HLine)
        sep_adb.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep_adb)

        lay.addWidget(_sec("ADB DEVICES"))
        self._adb_combo = QComboBox()
        self._adb_combo.setFont(QFont("Courier New", 8))
        self._adb_combo.setFixedHeight(28)
        self._adb_combo.setStyleSheet(f"""
            QComboBox {{
                background: #000d14; color: {C.WHITE};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 6px;
            }}
            QComboBox QAbstractItemView {{
                background: #000d14; color: {C.WHITE};
                selection-background-color: {C.PRI_GHO};
            }}
        """)
        adb_top = QHBoxLayout(); adb_top.setSpacing(5)
        adb_top.addWidget(self._adb_combo, stretch=1)
        self._adb_refresh_btn = QPushButton("⟳")
        self._adb_refresh_btn.setFixedSize(28, 28)
        self._adb_refresh_btn.setFont(QFont("Courier New", 11, QFont.Weight.Bold))
        self._adb_refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._adb_refresh_btn.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL}; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
        """)
        self._adb_refresh_btn.clicked.connect(self._refresh_adb_devices)
        adb_top.addWidget(self._adb_refresh_btn)
        lay.addLayout(adb_top)

        self._adb_mode = "wifi"
        adb_mode_row = QHBoxLayout(); adb_mode_row.setSpacing(5)
        self._adb_wifi_btn = QPushButton("📶 WiFi")
        self._adb_usb_btn = QPushButton("📺 USB-TV")
        for b in (self._adb_wifi_btn, self._adb_usb_btn):
            b.setFixedHeight(26)
            b.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self._adb_wifi_btn.clicked.connect(lambda: self._set_adb_mode("wifi"))
        self._adb_usb_btn.clicked.connect(lambda: self._set_adb_mode("usb"))
        adb_mode_row.addWidget(self._adb_wifi_btn, stretch=1)
        adb_mode_row.addWidget(self._adb_usb_btn, stretch=1)
        lay.addLayout(adb_mode_row)

        self._adb_ip = QLineEdit()
        self._adb_ip.setPlaceholderText("Device IP e.g. 192.168.1.10")
        self._adb_ip.setFont(QFont("Courier New", 8))
        self._adb_ip.setFixedHeight(28)
        self._adb_ip.setStyleSheet(f"""
            QLineEdit {{
                background: #000d14; color: {C.WHITE};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 7px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.PRI}; }}
        """)
        lay.addWidget(self._adb_ip)

        adb_pair_row = QHBoxLayout(); adb_pair_row.setSpacing(5)
        self._adb_port = QLineEdit()
        self._adb_port.setPlaceholderText("Port")
        self._adb_port.setFont(QFont("Courier New", 8))
        self._adb_port.setFixedHeight(28)
        self._adb_port.setFixedWidth(80)
        self._adb_port.setStyleSheet(f"""
            QLineEdit {{
                background: #000d14; color: {C.WHITE};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 7px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.PRI}; }}
        """)
        adb_pair_row.addWidget(self._adb_port)
        self._adb_code = QLineEdit()
        self._adb_code.setPlaceholderText("WiFi pairing code (6-digit)")
        self._adb_code.setFont(QFont("Courier New", 8))
        self._adb_code.setFixedHeight(28)
        self._adb_code.setStyleSheet(f"""
            QLineEdit {{
                background: #000d14; color: {C.WHITE};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 7px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.PRI}; }}
        """)
        adb_pair_row.addWidget(self._adb_code, stretch=1)
        lay.addLayout(adb_pair_row)

        adb_row = QHBoxLayout(); adb_row.setSpacing(5)
        self._adb_nick = QLineEdit()
        self._adb_nick.setPlaceholderText("Nickname (optional)")
        self._adb_nick.setFont(QFont("Courier New", 8))
        self._adb_nick.setFixedHeight(28)
        self._adb_nick.setStyleSheet(f"""
            QLineEdit {{
                background: #000d14; color: {C.WHITE};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 7px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.PRI}; }}
        """)
        adb_row.addWidget(self._adb_nick, stretch=1)
        self._adb_connect_btn = QPushButton("Connect")
        self._adb_connect_btn.setFixedHeight(28)
        self._adb_connect_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._adb_connect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._adb_connect_btn.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL}; color: {C.GREEN};
                border: 1px solid {C.GREEN}; border-radius: 3px; padding: 0 10px;
            }}
            QPushButton:hover {{ background: #001f10; }}
        """)
        self._adb_connect_btn.clicked.connect(self._on_adb_connect)
        adb_row.addWidget(self._adb_connect_btn)
        lay.addLayout(adb_row)

        self._adb_status = QLabel("No ADB device — IP daal ke Connect dabao")
        self._adb_status.setFont(QFont("Courier New", 7))
        self._adb_status.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._adb_status.setWordWrap(True)
        lay.addWidget(self._adb_status)

        adb_btns = QHBoxLayout(); adb_btns.setSpacing(5)
        self._adb_scan_btn = QPushButton("🔍 Scan WiFi")
        self._adb_scan_btn.setFixedHeight(28)
        self._adb_scan_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._adb_scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._adb_scan_btn.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL}; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
        """)
        self._adb_scan_btn.clicked.connect(self._on_adb_scan)
        adb_btns.addWidget(self._adb_scan_btn, stretch=1)
        self._adb_qr_btn = QPushButton("📷 QR")
        self._adb_qr_btn.setFixedHeight(28)
        self._adb_qr_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._adb_qr_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._adb_qr_btn.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL}; color: {C.ACC2};
                border: 1px solid {C.ACC2}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: #1a1400; }}
        """)
        self._adb_qr_btn.clicked.connect(self._on_adb_qr)
        adb_btns.addWidget(self._adb_qr_btn, stretch=1)
        lay.addLayout(adb_btns)
        self._adb_found: list[dict] = []
        self._set_adb_mode("wifi")
        QTimer.singleShot(1500, self._refresh_adb_devices)

        sep2 = QFrame(); sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep2)

        lay.addWidget(_sec("COMMAND INPUT"))
        lay.addLayout(self._build_input_row())

        self._mute_btn = QPushButton("🎙  MICROPHONE ACTIVE")
        self._mute_btn.setFixedHeight(30)
        self._mute_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._mute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mute_btn.clicked.connect(self._toggle_mute)
        self._style_mute_btn()
        lay.addWidget(self._mute_btn)

        fs_btn = QPushButton("⛶  FULLSCREEN  [F11]")
        fs_btn.setFixedHeight(26)
        fs_btn.setFont(QFont("Courier New", 7))
        fs_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        fs_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{
                color: {C.PRI}; border: 1px solid {C.BORDER_B};
            }}
        """)
        fs_btn.clicked.connect(self._toggle_fullscreen)
        lay.addWidget(fs_btn)

        return w

    def _build_input_row(self) -> QHBoxLayout:
        row = QHBoxLayout(); row.setSpacing(5)
        self._input = QLineEdit()
        self._input.setPlaceholderText("Type a command or question…")
        self._input.setFont(QFont("Courier New", 9))
        self._input.setFixedHeight(30)
        self._input.setStyleSheet(f"""
            QLineEdit {{
                background: #000d14; color: {C.WHITE};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 7px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.PRI}; }}
        """)
        self._input.returnPressed.connect(self._send)
        row.addWidget(self._input)

        send = QPushButton("▸")
        send.setFixedSize(30, 30)
        send.setFont(QFont("Courier New", 11, QFont.Weight.Bold))
        send.setCursor(Qt.CursorShape.PointingHandCursor)
        send.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL}; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
        """)
        send.clicked.connect(self._send)
        row.addWidget(send)
        return row

    def _build_footer(self) -> QWidget:
        w = QWidget()
        w.setFixedHeight(22)
        w.setStyleSheet(f"background: {C.DARK}; border-top: 1px solid {C.BORDER};")
        lay = QHBoxLayout(w); lay.setContentsMargins(14, 0, 14, 0)

        def _fl(txt, color=C.TEXT_MED):
            l = QLabel(txt); l.setFont(QFont("Courier New", 7))
            l.setStyleSheet(f"color: {color}; background: transparent;")
            return l

        lay.addWidget(_fl("[F4] Mute  ·  [F11] Fullscreen"))
        lay.addStretch()
        lay.addWidget(_fl("Sparkedix Industries  ·  REYA  ·  CLASSIFIED"))
        lay.addStretch()
        lay.addWidget(_fl("© STARK INDUSTRIES", C.PRI_DIM))
        return w

    def _browse_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select a file for Reya", str(Path.home()),
            "All Files (*.*);;"
            "Images (*.jpg *.jpeg *.png *.gif *.webp *.bmp *.svg);;"
            "Documents (*.pdf *.docx *.txt *.md *.pptx);;"
            "Data (*.csv *.xlsx *.json *.xml);;"
            "Code (*.py *.js *.ts *.html *.css *.java *.cpp *.go);;"
            "Audio (*.mp3 *.wav *.ogg *.m4a *.aac *.flac);;"
            "Video (*.mp4 *.avi *.mov *.mkv *.wmv *.webm);;"
            "Archives (*.zip *.rar *.tar *.gz *.7z)",
        )
        if path:
            self._on_file_selected(path)

    def _clear_file(self):
        self._current_file = None
        if hasattr(self, "_file_chip"):
            self._file_chip.setVisible(False)

    def _on_file_selected(self, path: str):
        self._current_file = path
        p    = Path(path)
        cat  = _file_category(p)
        icon, _ = _FILE_ICONS.get(cat, _FILE_ICONS["unknown"])
        size = _fmt_size(p.stat().st_size)
        if hasattr(self, "_file_hint"):
            self._file_hint.setText(f"{icon}  {p.name}  ·  {size}  ·  Tell Reya what to do with it")
        if hasattr(self, "_file_chip"):
            self._file_chip.setVisible(True)
        try:
            self._log.append_log(f"FILE: {p.name} ({size}) loaded")
        except Exception:
            pass
        if self.on_text_command:
            msg = (
                f"[FILE_UPLOADED] path={path} | name={p.name} | "
                f"type={p.suffix.lstrip('.')} | size={size} | "
                f"Briefly tell the user you can see the file '{p.name}' "
                f"({size}) has been uploaded and ask what they'd like to do with it."
            )
            threading.Thread(target=self.on_text_command, args=(msg,), daemon=True).start()

    @property
    def selected_adb_device(self) -> str:
        try:
            data = self._adb_combo.currentData()
            if data:
                return str(data)
            txt = self._adb_combo.currentText().strip()
            if txt and not txt.startswith("No "):
                return txt.split(" — ")[0].strip()
        except Exception:
            pass
        return ""

    def _refresh_adb_devices(self):
        try:
            from actions.adb_control import _load_store
            store = _load_store()
            devices = store.get("devices", [])
            default = store.get("default", "")
            self._adb_combo.blockSignals(True)
            self._adb_combo.clear()
            if not devices:
                self._adb_combo.addItem("No saved devices")
                self._adb_status.setText("No ADB device — IP daal ke Connect dabao")
            else:
                for d in devices:
                    nick = d.get("nickname") or d.get("auto_name") or d.get("address", "")
                    label = f"{nick} — {d.get('address', '')}"
                    if nick == default or d.get("address") == default:
                        label += " ★"
                    self._adb_combo.addItem(label, d.get("nickname") or d.get("address", ""))
                self._adb_status.setText(f"{len(devices)} device(s) saved · ★ = default")
            self._adb_combo.blockSignals(False)
        except Exception as e:
            try:
                self._adb_status.setText(f"ADB refresh failed: {e}")
            except Exception:
                pass

    def _set_adb_mode(self, mode: str):
        self._adb_mode = mode
        on = f"""
            QPushButton {{
                background: {C.PRI}; color: #001a22;
                border: none; border-radius: 3px; font-weight: bold;
            }}
        """
        off = f"""
            QPushButton {{
                background: #000d12; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
        """
        self._adb_wifi_btn.setStyleSheet(on if mode == "wifi" else off)
        self._adb_usb_btn.setStyleSheet(on if mode == "usb" else off)
        usb = (mode == "usb")
        self._adb_port.setEnabled(not usb)
        self._adb_code.setEnabled(not usb)
        if usb:
            self._adb_status.setText("USB-TV mode: TV ka IP daalo, Connect dabao (port auto 5555).")
        else:
            self._adb_status.setText("WiFi mode: IP + Port + Pairing code, ya Scan.")

    def _on_adb_connect(self):
        ip = self._adb_ip.text().strip()
        port = self._adb_port.text().strip()
        code = self._adb_code.text().strip()
        nick = self._adb_nick.text().strip()
        mode = getattr(self, "_adb_mode", "wifi")
        if mode == "usb":
            port, code = "", ""  # TV: sirf IP, pairing nahi
        if not ip:
            # One-tap: use WiFi-scanned device selected in dropdown
            sel = self.selected_adb_device
            if sel and (";" in sel or ":" in sel or "." in sel):
                ip = sel.split(";")[-1].strip()
                if not nick:
                    nick = sel.split(";")[0].strip() if ";" in sel else ""
            elif sel:
                self._adb_status.setText(f"'{sel}' already saved — selected, sir.")
                return
            else:
                self._adb_status.setText("Pehle Scan dabao ya device IP daalo, sir.")
                return
        if code:
            self._adb_status.setText(f"Pairing {ip}...")
            self._log.append_log(f"SYS: ADB pair+connect {ip}...")
        elif mode == "usb":
            self._adb_status.setText(f"Connecting TV {ip}:5555...")
            self._log.append_log(f"SYS: ADB USB-TV connect {ip}...")
        else:
            self._adb_status.setText(f"Connecting {ip}...")
            self._log.append_log(f"SYS: ADB connect {ip}...")
        threading.Thread(target=self._adb_connect_worker, args=(ip, port, code, nick, mode), daemon=True).start()

    def _adb_connect_worker(self, ip: str, port: str, code: str, nick: str, mode: str = "wifi"):
        try:
            from actions.adb_control import adb_control
            res = adb_control({"action": "connect", "ip": ip, "port": port,
                               "code": code, "nickname": nick, "mode": mode})
        except Exception as e:
            res = f"ADB error: {e}"
        self._log_sig.emit(f"SYS: {res}")
        QTimer.singleShot(0, self._refresh_adb_devices)
        try:
            self._adb_ip.clear()
            self._adb_port.clear()
            self._adb_code.clear()
            self._adb_nick.clear()
        except Exception:
            pass

    def _on_adb_scan(self):
        self._adb_status.setText("Scanning WiFi for phones... (4s)")
        self._log.append_log("SYS: ADB WiFi scan started...")
        threading.Thread(target=self._adb_scan_worker, daemon=True).start()

    def _adb_scan_worker(self):
        try:
            from actions.adb_discovery import scan as mdns_scan
            found = mdns_scan(timeout=4.0)
        except Exception as e:
            found = []
            self._log_sig.emit(f"SYS: ADB scan failed: {e}")
        self._adb_found = found
        if found:
            self._log_sig.emit(f"SYS: ADB scan found {len(found)} device(s).")
        else:
            self._log_sig.emit("SYS: ADB scan found nothing. Check Wireless debugging.")
        QTimer.singleShot(0, self._apply_adb_scan)

    def _apply_adb_scan(self):
        found = getattr(self, "_adb_found", [])
        self._refresh_adb_devices()
        if not found:
            self._adb_status.setText("Kuch nahi mila — phone me Wireless debugging ON karo.")
            return
        for d in found:
            addr = (d["addresses"][0] + f":{d['port']}"
                    if d["addresses"] and d.get("port") else (d.get("host") or d["name"]))
            label = f"📡 {d['name']} — {addr}"
            data = f"{d['name']};{addr}"
            exists = False
            for i in range(self._adb_combo.count()):
                if self._adb_combo.itemData(i) == data:
                    exists = True
                    break
            if not exists:
                self._adb_combo.addItem(label, data)
        # auto-select first discovered for one-tap connect
        for i in range(self._adb_combo.count()):
            if isinstance(self._adb_combo.itemData(i), str) and ";" in str(self._adb_combo.itemData(i)):
                self._adb_combo.setCurrentIndex(i)
                break
        self._adb_status.setText(f"{len(found)} mila! Select karke Connect dabao — IP typing nahi.")

    def _on_adb_qr(self):
        sel = self.selected_adb_device
        nick = self._adb_nick.text().strip()
        if ";" in (sel or ""):
            name, addr = sel.split(";", 1)
            payload = f"REYA-ADB|{nick or name}|{addr}"
            title = f"QR — {nick or name}"
        elif sel:
            payload = f"REYA-ADB|{sel}|saved"
            title = f"QR — {sel}"
        else:
            ip = self._adb_ip.text().strip()
            if not ip:
                self._adb_status.setText("QR ke liye pehle Scan karo ya IP daalo.")
                return
            payload = f"REYA-ADB|{nick or 'phone'}|{ip}"
            title = "QR — new device"
        try:
            import qrcode
            from PIL.ImageQt import ImageQt
            img = qrcode.make(payload, box_size=8, border=2).convert("RGB")
            pix = QPixmap.fromImage(ImageQt(img))
        except Exception as e:
            self._adb_status.setText(f"QR failed: {e} (pip install qrcode pillow)")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setFixedSize(320, 420)
        dlg.setStyleSheet(f"background: {C.DARK};")
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        head = QLabel(title)
        head.setFont(QFont("Courier New", 10, QFont.Weight.Bold))
        head.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        head.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(head)
        pic = QLabel()
        pic.setPixmap(pix.scaled(280, 280, Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation))
        pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(pic)
        info = QLabel(f"{payload}\n\nDusre phone/PC camera se scan karke details copy karo. Auto-connect ke liye Scan use karo.")
        info.setFont(QFont("Courier New", 7))
        info.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        info.setWordWrap(True)
        info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(info)
        close_btn = QPushButton("Close")
        close_btn.setFixedHeight(30)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL}; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; }}
        """)
        close_btn.clicked.connect(dlg.accept)
        lay.addWidget(close_btn)
        dlg.exec()

    def show_nostr_qr(self, png_path: str = "", nickname: str = ""):
        """Persistent Nostr pairing QR ko UI dialog me dikhao.
        main.py pair_qr se call hota hai + startup auto-show se.
        png_path missing ho to persistent file dhoondho.
        """
        from pathlib import Path as _P
        nick = str(nickname or "").strip().lower().replace(" ", "_")[:32]
        base = _P(__file__).resolve().parent
        cand = []
        if png_path:
            cand.append(_P(png_path))
        if nick:
            cand.append(base / f"reya-nostr-qr-{nick}.png")
        cand.append(base / "reya-nostr-qr-persistent.png")
        found = None
        for c in cand:
            try:
                if c and c.exists() and c.is_file():
                    found = c
                    break
            except Exception:
                continue
        if found is None:
            try:
                self._adb_status.setText("QR file nahi mili — 'QR dikha' bolo.")
            except Exception:
                pass
            return ""
        title = f"REYA Pair QR — {nick}" if nick else "REYA Pair QR — persistent"
        try:
            from PIL.ImageQt import ImageQt
            from PIL import Image as _Img
            img = _Img.open(str(found)).convert("RGB")
            pix = QPixmap.fromImage(ImageQt(img))
        except Exception as e:
            try:
                self._adb_status.setText(f"QR open failed: {e}")
            except Exception:
                pass
            # file to khul sakti hai bahar
            try:
                os.startfile(str(found))  # type: ignore[attr-defined]
            except Exception:
                pass
            return str(found)
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setFixedSize(340, 460)
        dlg.setStyleSheet(f"background: {C.DARK};")
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        head = QLabel(title)
        head.setFont(QFont("Courier New", 10, QFont.Weight.Bold))
        head.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        head.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(head)
        pic = QLabel()
        pic.setPixmap(pix.scaled(300, 300, Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation))
        pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(pic)
        info = QLabel(f"{found.name}\n\nPhone me REYA app > 'QR scan karke pair karo' se scan karo. "
                      f"Ye QR persistent hai — save karke kabhi bhi scan kar sakte ho."
                      + (f"\nDevice: {nick}" if nick else ""))
        info.setFont(QFont("Courier New", 7))
        info.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        info.setWordWrap(True)
        info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(info)
        close_btn = QPushButton("Close")
        close_btn.setFixedHeight(30)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL}; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; }}
        """)
        close_btn.clicked.connect(dlg.accept)
        lay.addWidget(close_btn)
        dlg.exec()
        return str(found)

    # ---------- settings drawer (left-corner ☰) ----------
    def _build_settings_drawer(self, parent: QWidget) -> QWidget:
        drawer = QWidget(parent)
        drawer.setGeometry(0, 0, min(380, parent.width()), parent.height())
        drawer.setStyleSheet(
            f"background: {C.DARK}; border-right: 1px solid {C.BORDER_B};"
        )

        outer = QVBoxLayout(drawer)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        head = QWidget()
        head.setFixedHeight(54)
        head.setStyleSheet(f"background: {C.PANEL}; border-bottom: 1px solid {C.BORDER};")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(12, 0, 8, 0)
        t = QLabel("⚙  SETTINGS")
        t.setFont(QFont("Courier New", 11, QFont.Weight.Bold))
        t.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hl.addWidget(t, stretch=1)
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(30, 30)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.RED}; border: 1px solid {C.RED}; }}
        """)
        close_btn.clicked.connect(self._toggle_settings)
        hl.addWidget(close_btn)
        outer.addWidget(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(f"background: {C.DARK}; border: none;")
        outer.addWidget(scroll, stretch=1)

        body = QWidget()
        body.setStyleSheet(f"background: {C.DARK};")
        lay = QVBoxLayout(body)
        lay.setContentsMargins(12, 10, 12, 14)
        lay.setSpacing(8)

        def _sec(txt):
            l = QLabel(f"▸ {txt}")
            l.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            l.setStyleSheet(
                f"color: {C.PRI}; background: transparent;"
                f"border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;"
            )
            return l

        def _inp(ph="", pwd=False):
            e = QLineEdit()
            e.setPlaceholderText(ph)
            if pwd:
                e.setEchoMode(QLineEdit.EchoMode.Password)
            e.setFont(QFont("Courier New", 8))
            e.setFixedHeight(30)
            e.setStyleSheet(f"""
                QLineEdit {{
                    background: #000d14; color: {C.WHITE};
                    border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 8px;
                }}
                QLineEdit:focus {{ border: 1px solid {C.PRI}; }}
            """)
            return e

        def _btn(txt, fg, border, hover_bg):
            b = QPushButton(txt)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(f"""
                QPushButton {{
                    background: {C.PANEL}; color: {fg};
                    border: 1px solid {border}; border-radius: 3px;
                }}
                QPushButton:hover {{ background: {hover_bg}; }}
            """)
            return b

        # ---- API / LLM ----
        lay.addWidget(_sec("API  /  LLM"))
        self._set_gemini = _inp("Gemini API key  (AIza…)", pwd=True)
        self._set_base_url = _inp("LLM base URL  (https://…/v1)")
        self._set_llm_key = _inp("LLM API key  (sk-… / nvapi-…)", pwd=True)
        self._set_model_id = _inp("LLM model ID  (e.g. gpt-4o-mini)")
        self._set_model_name = _inp("Model display name (optional)")
        for wdg, lbl in [
            (self._set_gemini, "GEMINI API KEY"),
            (self._set_base_url, "LLM BASE URL"),
            (self._set_llm_key, "LLM API KEY"),
            (self._set_model_id, "LLM MODEL ID"),
            (self._set_model_name, "MODEL NAME (optional)"),
        ]:
            cap = QLabel(lbl)
            cap.setFont(QFont("Courier New", 7))
            cap.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(cap)
            lay.addWidget(wdg)

        cap_os = QLabel("OPERATING SYSTEM")
        cap_os.setFont(QFont("Courier New", 7))
        cap_os.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        lay.addWidget(cap_os)
        os_row = QHBoxLayout(); os_row.setSpacing(5)
        self._set_os_btns: dict[str, QPushButton] = {}
        self._set_os = "windows"
        for key, label in [("windows", "⊞ Win"), ("mac", "macOS"), ("linux", "🐧 Linux")]:
            b = QPushButton(label)
            b.setFixedHeight(28)
            b.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _, k=key: self._set_api_os(k))
            os_row.addWidget(b, stretch=1)
            self._set_os_btns[key] = b
        lay.addLayout(os_row)

        save_btn = _btn("💾  SAVE API SETTINGS", C.GREEN, C.GREEN, "#001f10")
        save_btn.setFixedHeight(32)
        save_btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        save_btn.clicked.connect(self._save_api_settings)
        lay.addWidget(save_btn)
        self._set_api_status = QLabel("")
        self._set_api_status.setFont(QFont("Courier New", 7))
        self._set_api_status.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._set_api_status.setWordWrap(True)
        lay.addWidget(self._set_api_status)

        # ---- CODING AGENT (alag OpenAI-compatible key, parallel agent ke liye) ----
        lay.addWidget(_sec("CODING AGENT  (OpenAI-compatible, alag key)"))
        self._set_code_base_url = _inp("Coding base URL  (https://…/v1)")
        self._set_code_key = _inp("Coding API key  (sk-…)", pwd=True)
        self._set_code_model = _inp("Coding model ID  (e.g. qwen2.5-coder)")
        for wdg, lbl in [
            (self._set_code_base_url, "CODING BASE URL"),
            (self._set_code_key, "CODING API KEY"),
            (self._set_code_model, "CODING MODEL ID"),
        ]:
            cap = QLabel(lbl)
            cap.setFont(QFont("Courier New", 7))
            cap.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(cap)
            lay.addWidget(wdg)
        code_save_btn = _btn("💾  SAVE CODING AGENT", C.ACC2, C.ACC2, "#1a1400")
        code_save_btn.setFixedHeight(30)
        code_save_btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        code_save_btn.clicked.connect(self._save_code_settings)
        lay.addWidget(code_save_btn)
        self._set_code_status = QLabel("Khali = LLM wali key use hogi.")
        self._set_code_status.setFont(QFont("Courier New", 7))
        self._set_code_status.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._set_code_status.setWordWrap(True)
        lay.addWidget(self._set_code_status)

        # ---- NOTION (memory/tasks/notes sab Notion me) ----
        lay.addWidget(_sec("NOTION  (second brain — token + page URL)"))
        self._set_notion_token = _inp("Notion token  (ntn_…)", pwd=True)
        self._set_notion_page = _inp("REYA page URL  (notion.so/…)")
        for wdg, lbl in [
            (self._set_notion_token, "NOTION TOKEN"),
            (self._set_notion_page, "NOTION REYA PAGE URL"),
        ]:
            cap = QLabel(lbl)
            cap.setFont(QFont("Courier New", 7))
            cap.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(cap)
            lay.addWidget(wdg)
        notion_save_btn = _btn("💾  SAVE NOTION", C.ACC2, C.ACC2, "#1a1400")
        notion_save_btn.setFixedHeight(30)
        notion_save_btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        notion_save_btn.clicked.connect(self._save_notion_settings)
        lay.addWidget(notion_save_btn)
        notion_setup_btn = _btn("🔗  CONNECT & SETUP (DBs banao)", C.GREEN, C.GREEN, "#001f10")
        notion_setup_btn.setFixedHeight(30)
        notion_setup_btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        notion_setup_btn.clicked.connect(self._setup_notion)
        lay.addWidget(notion_setup_btn)
        self._set_notion_status = QLabel("Token + page URL daal ke CONNECT dabao.")
        self._set_notion_status.setFont(QFont("Courier New", 7))
        self._set_notion_status.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._set_notion_status.setWordWrap(True)
        lay.addWidget(self._set_notion_status)

        # ---- TERMUX (phone over MQTT, kahin se bhi) ----
        lay.addWidget(_sec("TERMUX  (phone MQTT — pair + secret)"))
        self._set_termux_phone = _inp("Phone ID  (pair se milta hai)")
        self._set_termux_broker = _inp("Broker  (default broker.emqx.io)")
        self._set_termux_secret = _inp("Secret  (pair se milta hai)", pwd=True)
        for wdg, lbl in [
            (self._set_termux_phone, "TERMUX PHONE ID"),
            (self._set_termux_broker, "TERMUX BROKER"),
            (self._set_termux_secret, "TERMUX SECRET"),
        ]:
            cap = QLabel(lbl)
            cap.setFont(QFont("Courier New", 7))
            cap.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(cap)
            lay.addWidget(wdg)
        termux_save_btn = _btn("💾  SAVE TERMUX", C.ACC2, C.ACC2, "#1a1400")
        termux_save_btn.setFixedHeight(30)
        termux_save_btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        termux_save_btn.clicked.connect(self._save_termux_settings)
        lay.addWidget(termux_save_btn)
        self._set_termux_status = QLabel("Pehli baar: voice me 'termux pair' bolo, phone agent me values bharo.")
        self._set_termux_status.setFont(QFont("Courier New", 7))
        self._set_termux_status.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._set_termux_status.setWordWrap(True)
        lay.addWidget(self._set_termux_status)

        # ---- VOICE ----
        lay.addWidget(_sec("VOICE  (Male / Female)"))
        self._voice_combo = QComboBox()
        self._voice_combo.setFont(QFont("Courier New", 8))
        self._voice_combo.setFixedHeight(28)
        self._voice_combo.setStyleSheet(f"""
            QComboBox {{
                background: #000d14; color: {C.WHITE};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 6px;
            }}
            QComboBox QAbstractItemView {{
                background: #000d14; color: {C.WHITE};
                selection-background-color: {C.PRI_GHO};
            }}
        """)
        for _vname, _vlabel in VOICE_OPTIONS:
            self._voice_combo.addItem(_vlabel, _vname)
        self._voice_combo.currentIndexChanged.connect(self._on_voice_changed)
        lay.addWidget(self._voice_combo)
        self._voice_status = QLabel("Select karte hi turant apply hogi — restart nahi chahiye.")
        self._voice_status.setFont(QFont("Courier New", 7))
        self._voice_status.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        self._voice_status.setWordWrap(True)
        lay.addWidget(self._voice_status)

        # ---- ROUTER (WiFi block/unblock) ----
        lay.addWidget(_sec("ROUTER  (WiFi block/unblock)"))
        self._set_router_ip = _inp("Router IP  (default 192.168.1.1)")
        self._set_router_user = _inp("Router username  (default admin)")
        self._set_router_pass = _inp("Router admin password", pwd=True)
        for wdg, lbl in [
            (self._set_router_ip, "ROUTER IP"),
            (self._set_router_user, "ROUTER USERNAME"),
            (self._set_router_pass, "ROUTER PASSWORD"),
        ]:
            cap = QLabel(lbl)
            cap.setFont(QFont("Courier New", 7))
            cap.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(cap)
            lay.addWidget(wdg)
        router_save_btn = _btn("💾  SAVE ROUTER LOGIN", C.ACC2, C.ACC2, "#1a1400")
        router_save_btn.setFixedHeight(30)
        router_save_btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        router_save_btn.clicked.connect(self._save_router_settings)
        lay.addWidget(router_save_btn)
        self._set_router_status = QLabel("")
        self._set_router_status.setFont(QFont("Courier New", 7))
        self._set_router_status.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._set_router_status.setWordWrap(True)
        lay.addWidget(self._set_router_status)

        # ---- ADB ----
        lay.addWidget(_sec("ADB  DEVICES"))
        self._adb_combo = QComboBox()
        self._adb_combo.setFont(QFont("Courier New", 8))
        self._adb_combo.setFixedHeight(28)
        self._adb_combo.setStyleSheet(f"""
            QComboBox {{
                background: #000d14; color: {C.WHITE};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 6px;
            }}
            QComboBox QAbstractItemView {{
                background: #000d14; color: {C.WHITE};
                selection-background-color: {C.PRI_GHO};
            }}
        """)
        adb_top = QHBoxLayout(); adb_top.setSpacing(5)
        adb_top.addWidget(self._adb_combo, stretch=1)
        self._adb_refresh_btn = QPushButton("⟳")
        self._adb_refresh_btn.setFixedSize(28, 28)
        self._adb_refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._adb_refresh_btn.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL}; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
        """)
        self._adb_refresh_btn.clicked.connect(self._refresh_adb_devices)
        adb_top.addWidget(self._adb_refresh_btn)
        lay.addLayout(adb_top)

        self._adb_mode = "wifi"
        adb_mode_row = QHBoxLayout(); adb_mode_row.setSpacing(5)
        self._adb_wifi_btn = QPushButton("📶 WiFi")
        self._adb_usb_btn = QPushButton("📺 USB-TV")
        for b in (self._adb_wifi_btn, self._adb_usb_btn):
            b.setFixedHeight(26)
            b.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self._adb_wifi_btn.clicked.connect(lambda: self._set_adb_mode("wifi"))
        self._adb_usb_btn.clicked.connect(lambda: self._set_adb_mode("usb"))
        adb_mode_row.addWidget(self._adb_wifi_btn, stretch=1)
        adb_mode_row.addWidget(self._adb_usb_btn, stretch=1)
        lay.addLayout(adb_mode_row)

        self._adb_ip = _inp("Device IP e.g. 192.168.1.10")
        lay.addWidget(self._adb_ip)
        pair_row = QHBoxLayout(); pair_row.setSpacing(5)
        self._adb_port = _inp("Port")
        self._adb_port.setFixedWidth(80)
        pair_row.addWidget(self._adb_port)
        self._adb_code = _inp("WiFi pairing code (6-digit)")
        pair_row.addWidget(self._adb_code, stretch=1)
        lay.addLayout(pair_row)

        nick_row = QHBoxLayout(); nick_row.setSpacing(5)
        self._adb_nick = _inp("Nickname (optional)")
        nick_row.addWidget(self._adb_nick, stretch=1)
        self._adb_connect_btn = _btn("Connect", C.GREEN, C.GREEN, "#001f10")
        self._adb_connect_btn.setFixedHeight(30)
        self._adb_connect_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._adb_connect_btn.clicked.connect(self._on_adb_connect)
        nick_row.addWidget(self._adb_connect_btn)
        lay.addLayout(nick_row)

        self._adb_status = QLabel("No ADB device — IP daal ke Connect dabao")
        self._adb_status.setFont(QFont("Courier New", 7))
        self._adb_status.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._adb_status.setWordWrap(True)
        lay.addWidget(self._adb_status)

        scan_row = QHBoxLayout(); scan_row.setSpacing(5)
        self._adb_scan_btn = _btn("🔍 Scan WiFi", C.PRI, C.PRI_DIM, C.PRI_GHO)
        self._adb_scan_btn.setFixedHeight(28)
        self._adb_scan_btn.clicked.connect(self._on_adb_scan)
        scan_row.addWidget(self._adb_scan_btn, stretch=1)
        self._adb_qr_btn = _btn("📷 QR", C.ACC2, C.ACC2, "#1a1400")
        self._adb_qr_btn.setFixedHeight(28)
        self._adb_qr_btn.clicked.connect(self._on_adb_qr)
        scan_row.addWidget(self._adb_qr_btn, stretch=1)
        lay.addLayout(scan_row)
        self._adb_found: list[dict] = []
        self._set_adb_mode("wifi")
        QTimer.singleShot(1500, self._refresh_adb_devices)

        # ---- SYSTEM ----
        lay.addWidget(_sec("SYSTEM"))
        info_box = QWidget()
        info_box.setStyleSheet(
            f"background: {C.PANEL2}; border: 1px solid {C.BORDER}; border-radius: 4px;"
        )
        ib = QVBoxLayout(info_box)
        ib.setContentsMargins(8, 6, 8, 6)
        ib.setSpacing(3)
        self._uptime_lbl = QLabel("UP  --:--")
        self._uptime_lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._uptime_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent; border: none;")
        ib.addWidget(self._uptime_lbl)
        self._proc_lbl = QLabel("PROC  --")
        self._proc_lbl.setFont(QFont("Courier New", 8))
        self._proc_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent; border: none;")
        ib.addWidget(self._proc_lbl)
        os_name = {"Windows": "WIN", "Darwin": "macOS", "Linux": "LINUX"}.get(_OS, _OS.upper())
        os_lbl = QLabel(f"OS  {os_name}")
        os_lbl.setFont(QFont("Courier New", 8))
        os_lbl.setStyleSheet(f"color: {C.ACC2}; background: transparent; border: none;")
        ib.addWidget(os_lbl)
        mute_row = QHBoxLayout()
        mute_cap = QLabel("MIC")
        mute_cap.setFont(QFont("Courier New", 8))
        mute_cap.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent; border: none;")
        mute_row.addWidget(mute_cap, stretch=1)
        self._sys_mute_lbl = QLabel("Active")
        self._sys_mute_lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._sys_mute_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent; border: none;")
        mute_row.addWidget(self._sys_mute_lbl)
        ib.addLayout(mute_row)
        lay.addWidget(info_box)

        sys_mute_btn = _btn("🎙  Toggle Mic  [F4]", C.GREEN, C.GREEN, "#001f10")
        sys_mute_btn.setFixedHeight(30)
        sys_mute_btn.clicked.connect(self._toggle_mute)
        lay.addWidget(sys_mute_btn)

        fs_btn = _btn("⛶  Fullscreen  [F11]", C.TEXT_MED, C.BORDER, C.PANEL)
        fs_btn.setFixedHeight(28)
        fs_btn.clicked.connect(self._toggle_fullscreen)
        lay.addWidget(fs_btn)

        lay.addStretch()
        scroll.setWidget(body)
        self._load_api_to_settings()
        return drawer

    def _toggle_settings(self):
        self._settings_open = not getattr(self, "_settings_open", False)
        cw = self.centralWidget()
        self._drawer.setGeometry(0, 0, min(380, cw.width()), cw.height())
        self._drawer.setVisible(self._settings_open)
        if self._settings_open:
            self._drawer.raise_()
            self._load_api_to_settings()
            self._refresh_adb_devices()

    def _set_api_os(self, key: str):
        self._set_os = key
        pal = {"windows": (C.PRI, "#001a22"), "mac": (C.ACC2, "#1a1400"), "linux": (C.GREEN, "#001a0d")}
        for k, btn in self._set_os_btns.items():
            if k == key:
                fg, bg = pal[k]
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: {fg}; color: {bg};
                        border: none; border-radius: 3px; font-weight: bold;
                    }}
                """)
            else:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: #000d12; color: {C.TEXT_DIM};
                        border: 1px solid {C.BORDER}; border-radius: 3px;
                    }}
                    QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
                """)

    def _load_api_to_settings(self):
        try:
            d = json.loads(API_FILE.read_text(encoding="utf-8")) if API_FILE.exists() else {}
        except Exception:
            d = {}
        try:
            self._set_gemini.setText(str(d.get("gemini_api_key", "")))
            self._set_base_url.setText(str(d.get("llm_base_url", "")))
            self._set_llm_key.setText(str(d.get("llm_api_key", "")))
            self._set_model_id.setText(str(d.get("llm_model", "")))
            self._set_model_name.setText(str(d.get("llm_model_name", "")))
            self._set_api_os(str(d.get("os_system", "windows") or "windows"))
        except Exception:
            pass
        try:
            self._set_code_base_url.setText(str(d.get("code_base_url", "")))
            self._set_code_key.setText(str(d.get("code_api_key", "")))
            self._set_code_model.setText(str(d.get("code_model", "")))
            if hasattr(self, "_set_code_status"):
                has_code = bool(str(d.get("code_api_key", "") or "").strip())
                self._set_code_status.setText(
                    "✅ Alag coding key set hai." if has_code
                    else "Khali = LLM wali key use hogi.")
        except Exception:
            pass
        try:
            self._set_notion_token.setText(str(d.get("notion_token", "")))
            self._set_notion_page.setText(str(d.get("notion_parent_page", "")))
            if hasattr(self, "_set_notion_status"):
                has_notion = bool(str(d.get("notion_token", "") or "").strip())
                has_db = bool(str(d.get("notion_memory_db", "") or "").strip())
                self._set_notion_status.setText(
                    "✅ Notion connected + DBs ready." if (has_notion and has_db)
                    else ("Token saved — CONNECT & SETUP dabao." if has_notion
                          else "Token + page URL daal ke CONNECT dabao."))
        except Exception:
            pass
        try:
            import os as _os
            _td = {}
            try:
                _tp = CONFIG_DIR / "termux.json"
                if _tp.exists():
                    _td = json.loads(_tp.read_text(encoding="utf-8")) or {}
            except Exception:
                _td = {}
            self._set_termux_phone.setText(str(_td.get("phone_id", "") or ""))
            self._set_termux_broker.setText(str(_td.get("broker", "") or ""))
            if hasattr(self, "_set_termux_status"):
                self._set_termux_status.setText(
                    "✅ Phone paired hai." if str(_td.get("phone_id", "") or "").strip()
                    else "Pehli baar: voice me 'termux pair' bolo, phone agent me values bharo.")
        except Exception:
            pass
        try:
            saved_voice = str(d.get("voice_name", "") or DEFAULT_VOICE).strip() or DEFAULT_VOICE
            idx = self._voice_combo.findData(saved_voice)
            if idx < 0:
                idx = self._voice_combo.findData(DEFAULT_VOICE)
            self._voice_combo.blockSignals(True)
            self._voice_combo.setCurrentIndex(max(0, idx))
            self._voice_combo.blockSignals(False)
        except Exception:
            pass
        try:
            rd = json.loads((CONFIG_DIR / "router.json").read_text(encoding="utf-8")) \
                if (CONFIG_DIR / "router.json").exists() else {}
            self._set_router_ip.setText(str(rd.get("ip", "") or ""))
            self._set_router_user.setText(str(rd.get("username", "") or ""))
            self._set_router_pass.setText(str(rd.get("password", "") or ""))
        except Exception:
            pass

    def _on_voice_changed(self, idx: int):
        """Voice dropdown se turant save + real-time apply (auto-reconnect, no restart)."""
        try:
            voice = self._voice_combo.itemData(idx) or DEFAULT_VOICE
            d = json.loads(API_FILE.read_text(encoding="utf-8")) if API_FILE.exists() else {}
            # Same voice dobara select hui to reconnect mat karo
            if str(d.get("voice_name", "") or "") == str(voice):
                return
            d["voice_name"] = str(voice)
            os.makedirs(CONFIG_DIR, exist_ok=True)
            API_FILE.write_text(json.dumps(d, indent=4), encoding="utf-8")
            self._voice_status.setText(f"🔄 Voice: {voice} — turant apply ho rahi hai…")
            try:
                self._log.append_log(f"SYS: Voice changed → {voice}. Reconnecting…")
            except Exception:
                pass
            # Real-time switch: live session ko turant reconnect karwao
            try:
                cb = getattr(self, "on_voice_changed", None)
                if callable(cb):
                    cb(str(voice))
                    return
            except Exception:
                pass
            self._voice_status.setText(f"✅ Voice: {voice} saved! Reconnect pe lagegi.")
        except Exception as e:
            try:
                self._voice_status.setText(f"❌ Voice save failed: {e}")
            except Exception:
                pass

    def _save_api_settings(self):
        gemini = self._set_gemini.text().strip()
        base_url = self._set_base_url.text().strip().rstrip("/")
        llm_key = self._set_llm_key.text().strip()
        model_id = self._set_model_id.text().strip()
        model_name = self._set_model_name.text().strip() or model_id
        os_name = getattr(self, "_set_os", "windows")
        try:
            voice = self._voice_combo.currentData() or DEFAULT_VOICE
        except Exception:
            voice = DEFAULT_VOICE
        if not gemini or not base_url or not llm_key or not model_id:
            self._set_api_status.setText("❌ Sab fields bharo: Gemini + URL + Key + Model ID.")
            try:
                self._log.append_log("SYS: Settings save failed — fields missing.")
            except Exception:
                pass
            return
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            try:
                existing = json.loads(API_FILE.read_text(encoding="utf-8")) if API_FILE.exists() else {}
                if not isinstance(existing, dict):
                    existing = {}
            except Exception:
                existing = {}
            existing.update({
                "gemini_api_key": gemini,
                "llm_base_url": base_url,
                "llm_api_key": llm_key,
                "llm_model": model_id,
                "llm_model_name": model_name or model_id,
                "os_system": os_name,
                "voice_name": str(voice),
            })
            API_FILE.write_text(json.dumps(existing, indent=4), encoding="utf-8")
            self._set_api_status.setText("✅ Saved! Restart ya reconnect pe naya key lagega.")
            try:
                self._log.append_log("SYS: API settings updated.")
            except Exception:
                pass
        except Exception as e:
            self._set_api_status.setText(f"❌ Save failed: {e}")

    def _save_code_settings(self):
        base_url = self._set_code_base_url.text().strip().rstrip("/")
        code_key = self._set_code_key.text().strip()
        code_model = self._set_code_model.text().strip()
        # Khali chhoda to fallback: keys hata do, LLM wali lagegi
        if not (base_url or code_key or code_model):
            try:
                d = json.loads(API_FILE.read_text(encoding="utf-8")) if API_FILE.exists() else {}
                for k in ("code_base_url", "code_api_key", "code_model"):
                    d.pop(k, None)
                API_FILE.write_text(json.dumps(d, indent=4), encoding="utf-8")
                self._set_code_status.setText("↩️ Cleared — ab LLM wali key use hogi.")
            except Exception as e:
                self._set_code_status.setText(f"❌ Clear failed: {e}")
            return
        if not (base_url and code_key and code_model):
            self._set_code_status.setText("❌ Teeno bharo: URL + Key + Model, ya teeno khali chhodo.")
            return
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            try:
                existing = json.loads(API_FILE.read_text(encoding="utf-8")) if API_FILE.exists() else {}
                if not isinstance(existing, dict):
                    existing = {}
            except Exception:
                existing = {}
            existing.update({
                "code_base_url": base_url,
                "code_api_key": code_key,
                "code_model": code_model,
            })
            API_FILE.write_text(json.dumps(existing, indent=4), encoding="utf-8")
            self._set_code_status.setText("✅ Coding key saved! Agla project isi se chalega.")
            try:
                self._log.append_log("SYS: Coding agent key updated.")
            except Exception:
                pass
        except Exception as e:
            self._set_code_status.setText(f"❌ Save failed: {e}")

    def _save_notion_settings(self):
        token = self._set_notion_token.text().strip()
        page = self._set_notion_page.text().strip()
        if not token:
            self._set_notion_status.setText("❌ Token dalo, sir (ntn_… se shuru).")
            return
        try:
            from core.notion_db import save_notion_config
            save_notion_config(token=token, parent_page=page)
            self._set_notion_status.setText(
                "✅ Token saved! Ab CONNECT & SETUP dabao (DBs banengi)."
                if page else "✅ Token saved! Page URL bhi daalo phir CONNECT dabao.")
            try:
                self._log.append_log("SYS: Notion token saved.")
            except Exception:
                pass
        except Exception as e:
            self._set_notion_status.setText(f"❌ Save failed: {e}")

    def _setup_notion(self):
        self._set_notion_status.setText("🔗 Notion se jud raha hoon…")
        def _run():
            try:
                from core.notion_db import ensure_databases
                token = self._set_notion_token.text().strip()
                page = self._set_notion_page.text().strip()
                made = ensure_databases(token=token, parent_page=page)
                n = len([v for v in made.values() if v])
                self._set_notion_status.setText(
                    f"✅ Connected! Memory/Tasks/Notes DBs ready ({n}/3).")
                try:
                    self._log.append_log("SYS: Notion connected, DBs ready.")
                except Exception:
                    pass
            except Exception as e:
                self._set_notion_status.setText(f"❌ {str(e)[:110]}")
        threading.Thread(target=_run, daemon=True).start()

    def _save_termux_settings(self):
        phone_id = self._set_termux_phone.text().strip()
        broker = self._set_termux_broker.text().strip()
        secret = self._set_termux_secret.text().strip()
        if not phone_id:
            self._set_termux_status.setText("❌ Phone ID dalo, sir (pair se milta hai).")
            return
        try:
            from actions.termux_control import save_termux_config
            save_termux_config(phone_id=phone_id, broker=broker, secret=secret)
            try:
                self._set_termux_secret.clear()
            except Exception:
                pass
            # Secret khali ho to purana bacha rehta hai (config merge hota hai)
            self._set_termux_status.setText(
                f"✅ Saved! '{phone_id}' — 'phone ka haal bata' bolke test karo.")
            try:
                self._log.append_log("SYS: Termux pairing saved.")
            except Exception:
                pass
        except Exception as e:
            self._set_termux_status.setText(f"❌ Save failed: {e}")

    def _save_router_settings(self):
        ip = self._set_router_ip.text().strip() or "192.168.1.1"
        username = self._set_router_user.text().strip() or "admin"
        password = self._set_router_pass.text()
        if not password:
            self._set_router_status.setText("❌ Password dalo, sir.")
            return
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            (CONFIG_DIR / "router.json").write_text(json.dumps({
                "ip": ip,
                "username": username,
                "password": password,
            }, indent=4), encoding="utf-8")
            self._set_router_status.setText("✅ Router login saved! 'kaun juda hai' bolke test karo.")
            try:
                self._log.append_log("SYS: Router login saved.")
            except Exception:
                pass
        except Exception as e:
            self._set_router_status.setText(f"❌ Save failed: {e}")

    def _toggle_mute(self):
        self._muted = not self._muted
        self.hud.muted = self._muted
        self._style_mute_btn()
        if self._muted:
            self._apply_state("MUTED")
            self._log.append_log("SYS: Microphone muted.")
        else:
            self._apply_state("LISTENING")
            self._log.append_log("SYS: Microphone active.")

    def _style_mute_btn(self):
        if not hasattr(self, "_mute_btn"):
            return
        if self._muted:
            self._mute_btn.setText("🔇")
            self._mute_btn.setToolTip("Microphone muted — click to unmute [F4]")
            self._mute_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #140006; color: {C.MUTED_C};
                    border: 1px solid {C.MUTED_C}; border-radius: 4px;
                }}
            """)
        else:
            self._mute_btn.setText("🎙")
            self._mute_btn.setToolTip("Microphone active — click to mute [F4]")
            self._mute_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #00140a; color: {C.GREEN};
                    border: 1px solid {C.GREEN}; border-radius: 4px;
                }}
                QPushButton:hover {{ background: #001f10; }}
            """)
        if hasattr(self, "_sys_mute_lbl"):
            self._sys_mute_lbl.setText("Muted" if self._muted else "Active")

    def _send(self):
        txt = self._input.text().strip()
        if not txt: return
        self._input.clear()
        self._log.append_log(f"You: {txt}")
        if self.on_text_command:
            threading.Thread(target=self.on_text_command, args=(txt,), daemon=True).start()

    def _apply_state(self, state: str):
        self.hud.state    = state
        self.hud.speaking = (state == "SPEAKING")

    def _check_config(self) -> bool:
        if not API_FILE.exists(): return False
        try:
            d = json.loads(API_FILE.read_text(encoding="utf-8"))
            has_gemini = bool(d.get("gemini_api_key"))
            has_os = bool(d.get("os_system"))
            has_new_llm = (bool(d.get("llm_api_key")) and
                           bool(d.get("llm_base_url")) and
                           bool(d.get("llm_model")))
            # Legacy: old openrouter-only setups keep working
            has_legacy = bool(d.get("openrouter_api_key"))
            return bool(has_gemini and has_os and (has_new_llm or has_legacy))
        except Exception:
            return False

    def _show_setup(self):
        ov = SetupOverlay(self.centralWidget())
        cw = self.centralWidget()
        ow, oh = 460, 620
        ov.setGeometry(
            (cw.width()  - ow) // 2,
            (cw.height() - oh) // 2,
            ow, oh,
        )
        ov.done.connect(self._on_setup_done)
        ov.show()
        self._overlay = ov

    # Change signature:
    def _on_setup_done(self, key: str, base_url: str, or_key: str, model_id: str, model_name: str, os_name: str):
        os.makedirs(CONFIG_DIR, exist_ok=True)
        try:
            existing = json.loads(API_FILE.read_text(encoding="utf-8")) if API_FILE.exists() else {}
            if not isinstance(existing, dict):
                existing = {}
        except Exception:
            existing = {}
        existing.update({
            "gemini_api_key":    key,
            "llm_base_url":      base_url,
            "llm_api_key":       or_key,
            "llm_model":         model_id,
            "llm_model_name":    model_name or model_id,
            "os_system":         os_name,
        })
        existing.setdefault("voice_name", DEFAULT_VOICE)
        API_FILE.write_text(json.dumps(existing, indent=4), encoding="utf-8")
        self._ready = True
        if self._overlay:
            self._overlay.hide()
            self._overlay = None
        self._apply_state("LISTENING")
        self._log.append_log(f"SYS: Initialised. OS={os_name.upper()}. Reya online.")

class _RootShim:
    def __init__(self, app: QApplication):
        self._app = app
    def mainloop(self):
        self._app.exec()
    def protocol(self, *_):
        pass


class MomoUI:
    def __init__(self, face_path: str, size=None):
        self._app = QApplication.instance() or QApplication(sys.argv)
        _setup_devanagari_fonts()
        self._app.setStyle("Fusion")
        self._set_window_icon()
        self._win = MainWindow(face_path)
        self._win.show()
        self.root = _RootShim(self._app)

    def _set_window_icon(self):
        """Load the REYA logo (.ico) from the bundled assets and set it on
        the app/taskbar icon. Works in dev (assets/ in repo) and frozen
        (sys._MEIPASS/assets/) builds; silently skips if missing."""
        try:
            from PyQt6.QtGui import QIcon
            cands = []
            meipass = getattr(sys, "_MEIPASS", None)
            if meipass:
                cands.append(Path(meipass) / "assets" / "reya.ico")
            cands.append(_base_dir() / "assets" / "reya.ico")
            for c in cands:
                if c.is_file():
                    self._app.setWindowIcon(QIcon(str(c)))
                    return
        except Exception:
            pass

    @property
    def muted(self) -> bool:
        return self._win._muted

    @muted.setter
    def muted(self, v: bool):
        if v != self._win._muted:
            self._win._toggle_mute()

    @property
    def current_file(self) -> str | None:
        return getattr(self._win, "_current_file", None)

    @property
    def ReyaUI(self):
        return self

    @property
    def selected_adb_device(self) -> str:
        try:
            return self._win.selected_adb_device or ""
        except Exception:
            return ""

    @property
    def selected_voice(self) -> str:
        try:
            return self._win._voice_combo.currentData() or DEFAULT_VOICE
        except Exception:
            return DEFAULT_VOICE

    @property
    def on_text_command(self):
        return self._win.on_text_command

    @on_text_command.setter
    def on_text_command(self, cb):
        self._win.on_text_command = cb

    @property
    def on_voice_changed(self):
        return getattr(self._win, "on_voice_changed", None)

    @on_voice_changed.setter
    def on_voice_changed(self, cb):
        self._win.on_voice_changed = cb

    def set_state(self, state: str):
        self._win._state_sig.emit(state)

    def write_log(self, text: str):
        self._win._log_sig.emit(text)

    def show_nostr_qr(self, png_path: str = "", nickname: str = "") -> str:
        # MainWindow dialog ko main thread me kholo (Qt thread-safe via timer)
        try:
            from PyQt6.QtCore import QTimer as _Q
            _Q.singleShot(0, lambda: self._win.show_nostr_qr(png_path, nickname))
        except Exception:
            try:
                return self._win.show_nostr_qr(png_path, nickname)
            except Exception:
                return png_path
        return png_path or ""

    def wait_for_api_key(self):
        while not self._win._ready:
            time.sleep(0.1)

    def start_speaking(self):
        self.set_state("SPEAKING")

    def stop_speaking(self):
        if not self.muted:
            self.set_state("LISTENING")


# New name — old imports keep working
ReyaUI = MomoUI