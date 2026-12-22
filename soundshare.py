"""SoundShare - play your PC's sound on several Bluetooth headphones at once.

Everything Windows plays on its default output is captured (WASAPI loopback)
and copied live to every output you switch on, each with its own delay.
Volume, mute and left/right ear are the devices' real Windows settings, and
App Routing sends single apps (Spotify, Chrome, ...) to a chosen device.
"""
import json
import math
import os
import queue
import random
import subprocess
import sys
import threading
import time
import warnings

sys.coinit_flags = 0  # one COM apartment (MTA) for SoundCard and comtypes alike

import customtkinter as ctk  # noqa: E402
import numpy as np  # noqa: E402
import soundcard as sc  # noqa: E402

import winaudio  # noqa: E402

warnings.filterwarnings("ignore")

APP_NAME = "SoundShare"
VERSION = "1.2.1"
PUBLISHER = "GT Gowtham"
HOMEPAGE = "https://github.com/GT-gowtham/SoundShare"
# Running from the Microsoft Store (MSIX) package?
PACKAGED = "\\WindowsApps\\" in (sys.executable or "")
RATE = 48000
BLOCK = 480  # 10 ms
CFG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME)
CFG_PATH = os.path.join(CFG_DIR, "config.json")

# ---- colours -------------------------------------------------------------
BG = "#0d1224"
SIDEBAR = "#10162c"
CARD = "#141b34"
CARD_HOVER = "#18203d"
BORDER = "#232c50"
ICON_BG = "#1c2444"
ACCENT = "#7b6cf6"
ACCENT_HOVER = "#8f82ff"
TEXT = "#eceefa"
MUTED = "#8b93b7"
FAINT = "#5d6690"
GREEN = "#22c55e"
BLUE = "#60a5fa"
TRACK = "#262f55"

ICON_FONT = "Segoe Fluent Icons"
GLYPH = {
    "home": "\uE80F", "settings": "\uE713", "headphones": "\uE7F6",
    "speaker": "\uE7F5", "monitor": "\uE7F4", "volume": "\uE767",
    "clock": "\uE823", "play": "\uE768", "refresh": "\uE72C",
    "check": "\uE73E", "reset": "\uE777", "help": "\uE897", "sound": "\uE995",
    "routing": "\uE8AB", "mute": "\uE74F", "app": "\uE737",
}

_ICON_CACHE = {}


def _icon_font_path():
    for f in ("SegoeIcons.ttf", "segmdl2.ttf"):
        p = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", f)
        if os.path.exists(p):
            return p
    return None


def icon(name, color=TEXT, size=16):
    """Render a Segoe Fluent icon glyph to a crisp CTkImage (for buttons)."""
    key = (name, color, size)
    if key not in _ICON_CACHE:
        from PIL import Image, ImageDraw, ImageFont
        s = size * 4
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        path = _icon_font_path()
        if path:
            font = ImageFont.truetype(path, int(s * 0.85))
            ImageDraw.Draw(img).text((s / 2, s / 2), GLYPH[name], font=font, fill=color, anchor="mm")
        _ICON_CACHE[key] = ctk.CTkImage(img, size=(size, size))
    return _ICON_CACHE[key]


def resource(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


# ---- config --------------------------------------------------------------
def load_cfg():
    cfg = {"auto_start": True, "sharing": True, "devices": {}}
    try:
        with open(CFG_PATH, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    return cfg


def save_cfg(cfg):
    try:
        os.makedirs(CFG_DIR, exist_ok=True)
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass


# ---- audio engine --------------------------------------------------------
class Output:
    """Plays copied audio on one device with its own delay.

    Loudness is the device's real Windows volume (winaudio.DeviceVolume), so the copy
    is played at full level here and the slider in the app moves the Windows volume.
    """

    def __init__(self, speaker, delay_ms, ear="Both"):
        self.speaker = speaker
        self.delay_ms = delay_ms
        self.ear = ear  # 'Both', 'L' or 'R': done in this mix, so it works on Bluetooth buds too
        self.q = queue.Queue(maxsize=400)
        self.running = True
        self.error = None
        threading.Thread(target=self._run, daemon=True).start()

    def push(self, block):
        try:
            self.q.put_nowait(block)
        except queue.Full:
            try:
                self.q.get_nowait()
                self.q.put_nowait(block)
            except Exception:
                pass

    def stop(self):
        self.running = False

    def _ears(self, block):
        if self.ear == "Both":
            return block
        out = np.zeros_like(block)
        out[:, 0 if self.ear == "L" else 1] = block.mean(axis=1)  # whole song in one ear
        return out

    def _run(self):
        zeros = np.zeros((BLOCK, 2), np.float32)
        while self.running:
            try:
                with self.speaker.player(samplerate=RATE, channels=2, blocksize=BLOCK) as player:
                    self.error = None
                    while self.running:
                        target = int(self.delay_ms * RATE / 1000 / BLOCK)
                        n = self.q.qsize()
                        if n > target + 6:  # drifted behind: catch up
                            for _ in range(n - target - 2):
                                try:
                                    self.q.get_nowait()
                                except queue.Empty:
                                    break
                        if n < target:
                            player.play(zeros)  # build up the requested delay
                            continue
                        try:
                            block = self.q.get(timeout=0.1)
                        except queue.Empty:
                            continue
                        player.play(self._ears(block))
            except Exception as e:  # device went away; retry quietly
                self.error = str(e)
                time.sleep(2)


class Engine:
    """Captures whatever plays on the Windows default output."""

    def __init__(self):
        self.outputs = {}  # device id -> Output
        self.source_id = None
        self.level = 0.0
        self.running = False
        self._restart = False

    def start(self):
        if self.running:
            return
        self.running = True
        threading.Thread(target=self._capture, daemon=True).start()

    def stop(self):
        self.running = False
        for o in self.outputs.values():
            o.stop()
        self.outputs.clear()
        self.level = 0.0

    def restart_capture(self):
        self._restart = True

    def set_output(self, speaker, on, delay=0, ear="Both"):
        if on and self.running and speaker.id != self.source_id:
            if speaker.id not in self.outputs:
                self.outputs[speaker.id] = Output(speaker, delay, ear)
        else:
            o = self.outputs.pop(speaker.id, None)
            if o:
                o.stop()

    def tune(self, dev_id, delay=None, ear=None):
        o = self.outputs.get(dev_id)
        if o:
            if delay is not None:
                o.delay_ms = delay
            if ear is not None:
                o.ear = ear

    def _capture(self):
        while self.running:
            try:
                src = sc.default_speaker()
                self.source_id = src.id
                mic = sc.get_microphone(src.id, include_loopback=True)
                with mic.recorder(samplerate=RATE, channels=2, blocksize=BLOCK) as rec:
                    self._restart = False
                    while self.running and not self._restart:
                        data = rec.record(numframes=BLOCK).astype(np.float32)
                        if data.ndim == 1:
                            data = np.stack([data, data], 1)
                        self.level = float(np.sqrt((data ** 2).mean()))
                        for o in list(self.outputs.values()):
                            o.push(data)
            except Exception:
                time.sleep(2)
        self.level = 0.0


# ---- small drawing helpers ----------------------------------------------
def rounded_rect(canvas, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return canvas.create_polygon(pts, smooth=True, **kw)


def mix(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def kind_of(name):
    n = name.lower()
    if "headphone" in n or "headset" in n or "buds" in n or "earbud" in n:
        return "headphones"
    if "nvidia" in n or "display" in n or "hdmi" in n or "monitor" in n:
        return "monitor"
    return "speaker"


def short_name(name):
    """'Headphones (2- GT's Earbuds)' -> "GT's Earbuds": the card's icon already says headphones."""
    if kind_of(name) == "headphones" and name.endswith(")") and " (" in name:
        inner = name[name.index(" (") + 2:-1]
        if len(inner) > 3 and inner[0].isdigit() and inner[1:3] == "- ":
            inner = inner[3:]
        return inner or name
    return name


# ---- UI ------------------------------------------------------------------
class Hero(ctk.CTkFrame):
    def __init__(self, master, app):
        super().__init__(master, fg_color=BG, corner_radius=0, height=200)
        self.app = app
        self.canvas = ctk.CTkCanvas(self, height=200, bg=BG, highlightthickness=0, bd=0)
        self.canvas.pack(fill="x")
        self.switch = ctk.CTkSwitch(self.canvas, text="", width=46, switch_width=44, switch_height=24,
                                    progress_color=ACCENT, button_color="#ffffff",
                                    button_hover_color="#f1f0ff", fg_color=TRACK,
                                    bg_color="#1a2147", command=app.toggle_sharing)
        self.bars = [0.2] * 5
        self.canvas.bind("<Configure>", lambda e: self.draw())

    def draw(self):
        c = self.canvas
        c.delete("all")
        w, h = max(c.winfo_width(), 400), 200
        # gradient panel
        steps = 60
        for i in range(steps):
            x1 = 2 + (w - 4) * i / steps
            x2 = 2 + (w - 4) * (i + 1) / steps + 1
            col = mix("#191f45", "#3a2f86", i / steps)
            c.create_rectangle(x1, 2, x2, h - 2, fill=col, outline="")
        # waves
        for k, (amp, off, col) in enumerate([(18, 0, "#3b3a8f"), (24, 1.7, "#4a3f9e"), (14, 3.1, "#2f2f7a")]):
            pts = []
            for x in range(0, w + 20, 20):
                pts += [x, h * 0.86 + amp * 0.5 * math.sin(x / 140 + off) + k * 5]
            c.create_line(pts, fill=col, width=2, smooth=True)
        # rounded mask corners
        r = 22
        for (x, y, sx, sy) in [(0, 0, 1, 1), (w, 0, -1, 1), (0, h, 1, -1), (w, h, -1, -1)]:
            cx, cy = x + sx * r, y + sy * r  # centre of the corner arc
            pts = [x, y]
            for k in range(11):
                a = math.pi / 2 * k / 10
                pts += [cx - sx * r * math.cos(a), cy - sy * r * math.sin(a)]
            c.create_polygon(pts, fill=BG, outline=BG)
        c.create_text(36, 40, text="AUDIO SHARING", anchor="w", fill="#a7aee0",
                      font=("Segoe UI Semibold", 10))
        c.create_text(34, 82, text="Listen Together", anchor="w", fill=TEXT,
                      font=("Segoe UI Semibold", 30))
        c.create_text(36, 132, anchor="nw", width=min(520, w - 380), fill="#b9bfe6",
                      font=("Segoe UI", 11),
                      text="Share your PC sound on several headphones at the same time. "
                           "Use the delay sliders below to keep everyone in sync.")
        # status pill
        px2, py1 = w - 34, 50
        px1, py2 = px2 - 290, py1 + 64
        rounded_rect(c, px1, py1, px2, py2, 18, fill="#1a2147", outline="#323b70")
        self.bar_ids = []
        for i in range(5):
            self.bar_ids.append(c.create_rectangle(0, 0, 0, 0, fill=ACCENT, outline=""))
        self._bar_box = (px1 + 20, py1 + 20, py1 + 44)
        on = self.app.engine.running
        c.create_text(px1 + 64, py1 + 24, text="SHARING ON" if on else "SHARING OFF", anchor="w",
                      fill=TEXT, font=("Segoe UI Semibold", 11))
        c.create_text(px1 + 64, py1 + 43, anchor="w", fill=MUTED, font=("Segoe UI", 10),
                      text="Copying PC sound" if on else "Turn on to share")
        c.create_window(px2 - 22, (py1 + py2) / 2, window=self.switch, anchor="e")
        self.update_bars()

    def update_bars(self):
        if not hasattr(self, "bar_ids"):
            return
        x0, top, bottom = self._bar_box
        lvl = min(1.0, self.app.engine.level * 6) if self.app.engine.running else 0.0
        for i, bid in enumerate(self.bar_ids):
            target = 0.15 + lvl * random.uniform(0.5, 1.0)
            self.bars[i] += (target - self.bars[i]) * 0.5
            hgt = (bottom - top) * self.bars[i]
            x = x0 + i * 7
            self.canvas.coords(bid, x, bottom - hgt, x + 4, bottom)
            self.canvas.itemconfigure(bid, fill=ACCENT if lvl > 0.02 else FAINT)


class DeviceCard(ctk.CTkFrame):
    """One output device. Volume, mute and ears are the device's real Windows settings;
    devices other than the Windows output also get a sharing switch and a delay."""

    EARS = {"Left": "L", "Both": "Both", "Right": "R"}

    def __init__(self, master, app, speaker, is_source):
        super().__init__(master, fg_color=CARD, corner_radius=18, border_width=1, border_color=BORDER)
        self.app, self.speaker, self.is_source = app, speaker, is_source
        self.vol = app.device_volume(speaker.id)
        self._touched = 0.0
        st = app.device_state(speaker.name)

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=18, pady=(18, 6))
        ib = ctk.CTkFrame(top, width=46, height=46, corner_radius=12, fg_color=ICON_BG)
        ib.pack(side="left")
        ib.pack_propagate(False)
        ctk.CTkLabel(ib, text="", image=icon(kind_of(speaker.name), TEXT, 22)).pack(expand=True)
        ctk.CTkFrame(top, width=10, height=10, corner_radius=5, fg_color=GREEN,
                     border_width=2, border_color=CARD).place(x=38, y=-1)

        info = ctk.CTkFrame(top, fg_color="transparent")  # packed last so a long name can't hide the switch
        name = short_name(speaker.name)
        name = name if len(name) <= 30 else name[:29] + "…"
        ctk.CTkLabel(info, text=name, font=("Segoe UI Semibold", 14), text_color=TEXT,
                     anchor="w").pack(fill="x")
        ctk.CTkLabel(info, text="Windows output · plays directly" if is_source else "Connected",
                     font=("Segoe UI", 11), text_color=GREEN if is_source else BLUE,
                     anchor="w").pack(fill="x")

        if is_source:
            ctk.CTkLabel(top, text="", image=icon("check", ACCENT, 14), width=30, height=30,
                         corner_radius=15, fg_color="#232b55").pack(side="right")
        else:
            self.switch = ctk.CTkSwitch(top, text="", width=46, switch_width=44, switch_height=24,
                                        progress_color=ACCENT, fg_color=TRACK, button_color="#ffffff",
                                        button_hover_color="#f1f0ff", command=self.on_toggle)
            self.switch.pack(side="right")
            if st["enabled"]:
                self.switch.select()
        info.pack(side="left", padx=12, fill="x", expand=True)

        # Copies get ears in SoundShare's own mix. The Windows output can only use the
        # Windows balance, which Bluetooth buds with hardware volume don't support.
        self.soft_ears = not is_source
        self.ear_btn = None
        if self.vol:
            self._volume_row()
        if self.soft_ears or (self.vol and self.vol.supports_balance()):
            self._ear_row()
            if self.soft_ears:
                self.ear_btn.set({v_: k for k, v_ in self.EARS.items()}.get(st["ear"], "Both"))
        elif is_source:
            ctk.CTkLabel(self, text="Left / Right ears work on the shared buds", wraplength=300, justify="left",
                         font=("Segoe UI", 10), text_color=MUTED, anchor="w").pack(fill="x", padx=20,
                                                                                  pady=(10, 0))
        if not is_source:
            self._delay_row(st["delay"])
        else:
            ctk.CTkButton(self, text="Change Windows output", height=32, corner_radius=10,
                          fg_color=ICON_BG, hover_color=TRACK, text_color=TEXT,
                          font=("Segoe UI Semibold", 11),
                          command=lambda: os.startfile("ms-settings:sound")).pack(anchor="w", padx=20,
                                                                                  pady=(12, 0))
        ctk.CTkFrame(self, height=14, fg_color="transparent").pack()
        self.sync()

    # -- rows --
    def _head(self, title):
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=20, pady=(12, 0))
        ctk.CTkLabel(head, text=title, font=("Segoe UI Semibold", 10), text_color=MUTED).pack(side="left")
        return head

    def _slider(self, lo, hi, value, cmd, glyph_btn):
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(2, 2))
        glyph_btn(row)
        s = ctk.CTkSlider(row, from_=lo, to=hi, number_of_steps=hi - lo, height=16,
                          progress_color="#e9e7ff", fg_color=TRACK, button_color="#ffffff",
                          button_hover_color=ACCENT_HOVER, command=cmd)
        s.set(value)
        s.pack(side="left", fill="x", expand=True, padx=(4, 0))
        return s

    def _volume_row(self):
        head = self._head("VOLUME")
        self.vol_val = ctk.CTkLabel(head, text="", font=("Segoe UI Semibold", 11), text_color=TEXT)
        self.vol_val.pack(side="right")

        def mute_btn(row):
            self.mute_btn = ctk.CTkButton(row, text="", image=icon("volume", MUTED, 14), width=26,
                                          height=24, fg_color="transparent", hover_color=TRACK,
                                          command=self.on_mute)
            self.mute_btn.pack(side="left")
        self.vol_slider = self._slider(0, 100, self.vol.get(), self.on_volume, mute_btn)

    def _ear_row(self):
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=20, pady=(10, 0))
        ctk.CTkLabel(row, text="EARS", font=("Segoe UI Semibold", 10), text_color=MUTED).pack(side="left")
        self.ear_btn = ctk.CTkSegmentedButton(
            row, values=list(self.EARS), command=self.on_ear, height=28, corner_radius=8,
            font=("Segoe UI Semibold", 11), fg_color=ICON_BG, selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER, unselected_color=ICON_BG,
            unselected_hover_color=TRACK, text_color=TEXT)
        self.ear_btn.pack(side="right")

    def _delay_row(self, delay):
        head = self._head("LATENCY OFFSET")
        self.delay_val = ctk.CTkLabel(head, text=f"+{delay} ms", font=("Segoe UI Semibold", 11),
                                      text_color=TEXT)
        self.delay_val.pack(side="right")
        ctk.CTkButton(head, text="", image=icon("reset", MUTED, 12), width=22, height=20,
                      fg_color="transparent", hover_color=TRACK,
                      command=lambda: (self.delay_slider.set(0), self.on_delay(0))).pack(side="left", padx=6)

        def clock(row):
            ctk.CTkLabel(row, text="", image=icon("clock", MUTED, 14), width=26).pack(side="left")
        self.delay_slider = self._slider(0, 400, delay, self.on_delay, clock)

    # -- live sync with Windows (headphone buttons, taskbar, other apps) --
    def sync(self):
        if not self.vol:
            return
        try:
            v, muted = self.vol.get(), self.vol.muted()
            ear = "Both" if self.soft_ears else self.vol.ear()
        except Exception:
            return
        if time.time() - self._touched > 1.5:
            self.vol_slider.set(v)
        self.vol_val.configure(text="Muted" if muted else f"{v}%",
                               text_color=MUTED if muted else TEXT)
        self.mute_btn.configure(image=icon("mute" if muted else "volume", "#f87171" if muted else MUTED, 14))
        if self.ear_btn and not self.soft_ears:
            label = {v_: k for k, v_ in self.EARS.items()}[ear]
            if self.ear_btn.get() != label:
                self.ear_btn.set(label)

    # -- actions --
    def on_toggle(self):
        on = bool(self.switch.get())
        st = self.app.device_state(self.speaker.name)
        st["enabled"] = on
        self.app.engine.set_output(self.speaker, on, st["delay"], st["ear"])
        self.app.save()

    def on_volume(self, v):
        self._touched = time.time()
        try:
            self.vol.set(int(v))
            if self.vol.muted() and v > 0:
                self.vol.set_muted(False)
        except Exception:
            pass
        self.vol_val.configure(text=f"{int(v)}%", text_color=TEXT)

    def on_mute(self):
        try:
            self.vol.set_muted(not self.vol.muted())
        except Exception:
            pass
        self.sync()

    def on_ear(self, label):
        ear = self.EARS[label]
        if self.soft_ears:
            self.app.device_state(self.speaker.name)["ear"] = ear
            self.app.engine.tune(self.speaker.id, ear=ear)
            self.app.save()
            return
        try:
            self.vol.set_ear(ear)
        except Exception:
            pass

    def on_delay(self, v):
        v = int(v)
        self.delay_val.configure(text=f"+{v} ms")
        self.app.device_state(self.speaker.name)["delay"] = v
        self.app.engine.tune(self.speaker.id, v)
        self.app.save_later()


class AppRow(ctk.CTkFrame):
    """One app with sound: which device it plays on, and its own volume."""

    def __init__(self, master, app, exe, info):
        super().__init__(master, fg_color=CARD, corner_radius=16, border_width=1, border_color=BORDER)
        self.app, self.exe, self.info = app, exe, info
        self._touched = 0.0
        rule = app.route_rule(exe)

        img = app.app_icon(info["path"])
        ib = ctk.CTkFrame(self, width=44, height=44, corner_radius=12, fg_color=ICON_BG)
        ib.pack(side="left", padx=(16, 12), pady=14)
        ib.pack_propagate(False)
        ctk.CTkLabel(ib, text="", image=img or icon("app", TEXT, 20)).pack(expand=True)

        txt = ctk.CTkFrame(self, fg_color="transparent")
        txt.pack(side="left", fill="x", expand=True)
        name = app.app_name(info["path"])
        ctk.CTkLabel(txt, text=name if len(name) <= 28 else name[:27] + "…",
                     font=("Segoe UI Semibold", 14), text_color=TEXT, anchor="w").pack(fill="x")
        self.status = ctk.CTkLabel(txt, text="", font=("Segoe UI", 11), anchor="w")
        self.status.pack(fill="x")

        self.switch = ctk.CTkSwitch(self, text="", width=46, switch_width=44, switch_height=24,
                                    progress_color=ACCENT, fg_color=TRACK, button_color="#ffffff",
                                    button_hover_color="#f1f0ff", command=self.on_toggle)
        self.switch.pack(side="right", padx=(10, 18))
        if rule.get("on"):
            self.switch.select()

        names = [s.name for s in app.speakers] or ["No outputs"]
        self.menu = ctk.CTkOptionMenu(self, values=names, width=240, height=34, corner_radius=10,
                                      fg_color=ICON_BG, button_color=ICON_BG, button_hover_color=TRACK,
                                      dropdown_fg_color=CARD, dropdown_hover_color=TRACK,
                                      dropdown_text_color=TEXT, text_color=TEXT,
                                      font=("Segoe UI", 12), dropdown_font=("Segoe UI", 12),
                                      dynamic_resizing=False, command=self.on_device)
        self.menu.set(rule.get("device") if rule.get("device") in names else app.current_device_name(info))
        self.menu.pack(side="right", padx=8)

        self.vol_val = ctk.CTkLabel(self, text="", width=42, font=("Segoe UI Semibold", 11), text_color=TEXT)
        self.vol_val.pack(side="right")
        self.slider = ctk.CTkSlider(self, from_=0, to=100, number_of_steps=100, width=130, height=16,
                                    progress_color="#e9e7ff", fg_color=TRACK, button_color="#ffffff",
                                    button_hover_color=ACCENT_HOVER, command=self.on_volume)
        self.slider.pack(side="right", padx=(4, 6))
        self.mute_btn = ctk.CTkButton(self, text="", image=icon("volume", MUTED, 14), width=26, height=24,
                                      fg_color="transparent", hover_color=TRACK, command=self.on_mute)
        self.mute_btn.pack(side="right")
        self.update_info(info)

    def update_info(self, info):
        self.info = info
        playing = info["playing"]
        self.status.configure(text="●  Playing" if playing else "Running",
                              text_color=GREEN if playing else MUTED)
        try:
            sv = info["volumes"][0]
            v, muted = int(round(sv.GetMasterVolume() * 100)), bool(sv.GetMute())
        except Exception:
            return
        if time.time() - self._touched > 1.5:
            self.slider.set(v)
        self.vol_val.configure(text="Muted" if muted else f"{v}%", text_color=MUTED if muted else TEXT)
        self.mute_btn.configure(image=icon("mute" if muted else "volume", "#f87171" if muted else MUTED, 14))

    def on_toggle(self):
        if self.switch.get():
            self.app.route_app(self.exe, self.menu.get())
        else:
            self.app.unroute_app(self.exe)

    def on_device(self, name):
        rule = self.app.route_rule(self.exe)
        rule["device"] = name
        if not self.switch.get():  # picking a device turns routing on
            self.switch.select()
        self.app.route_app(self.exe, name)

    def on_volume(self, v):
        self._touched = time.time()
        for sv in self.info["volumes"]:
            try:
                sv.SetMasterVolume(v / 100.0, None)
                if v > 0 and sv.GetMute():
                    sv.SetMute(0, None)
            except Exception:
                pass
        self.vol_val.configure(text=f"{int(v)}%", text_color=TEXT)

    def on_mute(self):
        try:
            muted = not self.info["volumes"][0].GetMute()
            for sv in self.info["volumes"]:
                sv.SetMute(1 if muted else 0, None)
        except Exception:
            pass
        self.update_info(self.info)


class App(ctk.CTk):
    def __init__(self):
        super().__init__(fg_color=BG)
        ctk.set_appearance_mode("dark")
        self.title(APP_NAME)
        self.geometry("1180x740")
        self.minsize(760, 560)
        try:
            self.iconbitmap(resource("soundshare.ico"))
        except Exception:
            pass
        self.cfg = load_cfg()
        self.cfg.setdefault("routes", {})
        self.engine = Engine()
        self.router = winaudio.AppRouter()
        self.speakers, self.default_id = [], None
        self._dev_sig = None
        self._save_job = None
        self.cards = []
        self.app_rows = {}
        self._vol_cache, self._icon_cache, self._name_cache = {}, {}, {}
        self._routed = {}  # pid -> device id we last sent it to
        self._rows_stale = True
        self._ticks = 0
        self.page = "home"

        self._build_sidebar()
        self.pages = {}
        self.content = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        self.content.pack(side="left", fill="both", expand=True)
        self._build_home()
        self._build_routing()
        self._build_settings()
        self.show("home")

        self.refresh_devices(initial=True)
        if self.cfg.get("auto_start", True) and self.cfg.get("sharing", True):
            self.start_sharing()
        self.hero.draw()
        self._tick()
        self._sync_tick()
        threading.Thread(target=self._watch_devices, daemon=True).start()
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    # -- layout --
    def _build_sidebar(self):
        sb = ctk.CTkFrame(self, width=220, fg_color=SIDEBAR, corner_radius=0)
        sb.pack(side="left", fill="y")
        sb.pack_propagate(False)
        ctk.CTkFrame(self, width=1, fg_color=BORDER, corner_radius=0).pack(side="left", fill="y")
        logo = ctk.CTkFrame(sb, fg_color="transparent")
        logo.pack(fill="x", padx=22, pady=(26, 30))
        mark = ctk.CTkLabel(logo, text=GLYPH["headphones"], width=36, height=36, corner_radius=10,
                            fg_color=ACCENT, text_color="#ffffff", font=(ICON_FONT, 18))
        mark.pack(side="left")
        ctk.CTkLabel(logo, text=APP_NAME, font=("Segoe UI Semibold", 18),
                     text_color=TEXT).pack(side="left", padx=10)
        self.nav = {}
        for key, label in [("home", "Home"), ("routing", "App Routing"), ("settings", "Settings")]:
            b = ctk.CTkButton(sb, text=f"  {label}", image=icon(key, MUTED, 16), compound="left",
                              anchor="w", height=42, corner_radius=12,
                              font=("Segoe UI Semibold", 13), fg_color="transparent",
                              hover_color=CARD_HOVER, text_color=MUTED,
                              command=lambda k=key: self.show(k))
            b.pack(fill="x", padx=16, pady=3)
            self.nav[key] = b
        bottom = ctk.CTkFrame(sb, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=22, pady=20)
        self.status_dot = ctk.CTkFrame(bottom, width=8, height=8, corner_radius=4, fg_color=FAINT)
        self.status_dot.pack(side="left")
        self.status_lbl = ctk.CTkLabel(bottom, text="IDLE", font=("Segoe UI Semibold", 10),
                                       text_color=MUTED)
        self.status_lbl.pack(side="left", padx=8)
        ctk.CTkLabel(bottom, text=f"v{VERSION}", font=("Segoe UI", 10),
                     text_color=FAINT).pack(side="right")

    def _build_home(self):
        page = ctk.CTkScrollableFrame(self.content, fg_color=BG, corner_radius=0,
                                      scrollbar_button_color=BORDER)
        self.pages["home"] = page
        self.hero = Hero(page, self)
        self.hero.pack(fill="x", padx=26, pady=(26, 18))
        head = ctk.CTkFrame(page, fg_color="transparent")
        head.pack(fill="x", padx=28, pady=(6, 12))
        ctk.CTkFrame(head, width=4, height=22, corner_radius=2, fg_color=ACCENT).pack(side="left")
        ctk.CTkLabel(head, text="Audio Outputs", font=("Segoe UI Semibold", 19),
                     text_color=TEXT).pack(side="left", padx=10)
        for glyph, text, cmd in [("play", "Play Test Tone", self.test_tone),
                                 ("refresh", "Refresh", lambda: self.refresh_devices(force=True))]:
            ctk.CTkButton(head, text=f" {text}", image=icon(glyph, TEXT, 14), compound="left",
                          height=36, corner_radius=18,
                          font=("Segoe UI Semibold", 12), fg_color=CARD, hover_color=CARD_HOVER,
                          border_width=1, border_color=BORDER, text_color=TEXT,
                          command=cmd).pack(side="right", padx=4)
        self.grid_frame = ctk.CTkFrame(page, fg_color="transparent")
        self.grid_frame.pack(fill="both", expand=True, padx=22, pady=(0, 24))
        self.grid_frame.bind("<Configure>", lambda e: self._regrid())
        self._cols = 0

    def _build_routing(self):
        page = ctk.CTkScrollableFrame(self.content, fg_color=BG, corner_radius=0,
                                      scrollbar_button_color=BORDER)
        self.pages["routing"] = page
        head = ctk.CTkFrame(page, fg_color="transparent")
        head.pack(fill="x", padx=30, pady=(30, 4))
        ctk.CTkLabel(head, text="App Routing", font=("Segoe UI Semibold", 26),
                     text_color=TEXT).pack(side="left")
        ctk.CTkButton(head, text=" Refresh", image=icon("refresh", TEXT, 14), compound="left",
                      height=36, corner_radius=18, font=("Segoe UI Semibold", 12), fg_color=CARD,
                      hover_color=CARD_HOVER, border_width=1, border_color=BORDER, text_color=TEXT,
                      command=lambda: self.refresh_apps(force=True)).pack(side="right")
        ctk.CTkLabel(page, anchor="w", justify="left", font=("Segoe UI", 12), text_color=MUTED,
                     text="Send an app to its own headphones, for example Spotify to one pair and a "
                          "game to the other. The slider changes only that app's volume.").pack(
            fill="x", padx=30, pady=(0, 16))
        self.routing_note = ctk.CTkLabel(page, text="", font=("Segoe UI", 12), text_color=MUTED,
                                         anchor="w", justify="left", wraplength=760)
        self.app_list = ctk.CTkFrame(page, fg_color="transparent")
        self.app_list.pack(fill="both", expand=True, padx=26, pady=(0, 24))
        if not self.router.available:
            self.routing_note.configure(text="This version of Windows does not allow per-app output "
                                             "devices, so only app volume can be changed here.")
            self.routing_note.pack(fill="x", padx=30, before=self.app_list)

    def _build_settings(self):
        page = ctk.CTkScrollableFrame(self.content, fg_color=BG, corner_radius=0)
        self.pages["settings"] = page
        ctk.CTkLabel(page, text="Settings", font=("Segoe UI Semibold", 26),
                     text_color=TEXT).pack(anchor="w", padx=30, pady=(30, 16))

        def option(title, desc, value, cmd):
            box = ctk.CTkFrame(page, fg_color=CARD, corner_radius=16, border_width=1,
                               border_color=BORDER)
            box.pack(fill="x", padx=28, pady=6)
            txt = ctk.CTkFrame(box, fg_color="transparent")
            txt.pack(side="left", padx=20, pady=16, fill="x", expand=True)
            ctk.CTkLabel(txt, text=title, font=("Segoe UI Semibold", 14), text_color=TEXT,
                         anchor="w").pack(fill="x")
            ctk.CTkLabel(txt, text=desc, font=("Segoe UI", 11), text_color=MUTED,
                         anchor="w").pack(fill="x")
            sw = ctk.CTkSwitch(box, text="", width=46, switch_width=44, switch_height=24,
                               progress_color=ACCENT, fg_color=TRACK, button_color="#ffffff")
            sw.configure(command=lambda: cmd(bool(sw.get())))
            if value:
                sw.select()
            sw.pack(side="right", padx=20)

        option("Start sharing when the app opens",
               "Your chosen headphones get sound right away.",
               self.cfg.get("auto_start", True), self._set_autostart_share)
        if not PACKAGED:  # Store apps manage startup through Windows Settings → Apps → Startup
            option("Open SoundShare when Windows starts",
                   "Adds SoundShare to your Startup folder.",
                   os.path.exists(self._startup_lnk()), self._set_run_at_login)

        about = ctk.CTkFrame(page, fg_color=CARD, corner_radius=16, border_width=1, border_color=BORDER)
        about.pack(fill="x", padx=28, pady=(18, 6))
        row = ctk.CTkFrame(about, fg_color="transparent")
        row.pack(fill="x", padx=20, pady=16)
        ctk.CTkLabel(row, text="", image=icon("headphones", "#ffffff", 22), width=44, height=44,
                     corner_radius=12, fg_color=ACCENT).pack(side="left")
        txt = ctk.CTkFrame(row, fg_color="transparent")
        txt.pack(side="left", padx=14)
        ctk.CTkLabel(txt, text=f"{APP_NAME}  {VERSION}", font=("Segoe UI Semibold", 14),
                     text_color=TEXT, anchor="w").pack(fill="x")
        ctk.CTkLabel(txt, text=f"Published by {PUBLISHER}", font=("Segoe UI", 11),
                     text_color=MUTED, anchor="w").pack(fill="x")
        ctk.CTkButton(row, text=" Website", image=icon("help", TEXT, 14), compound="left",
                      height=34, corner_radius=17, font=("Segoe UI Semibold", 12),
                      fg_color=ICON_BG, hover_color=TRACK, text_color=TEXT,
                      command=lambda: os.startfile(HOMEPAGE)).pack(side="right")

        tips = ctk.CTkFrame(page, fg_color=CARD, corner_radius=16, border_width=1, border_color=BORDER)
        tips.pack(fill="x", padx=28, pady=(18, 6))
        ctk.CTkLabel(tips, text="  Tips", image=icon("help", TEXT, 16), compound="left",
                     font=("Segoe UI Semibold", 14),
                     text_color=TEXT, anchor="w").pack(fill="x", padx=20, pady=(16, 6))
        for t in ["Pick one pair as the Windows sound output – SoundShare copies its sound to the others.",
                  "If one pair sounds a little ahead, raise its Latency Offset until both match.",
                  "Never pick a “Hands-Free” device in Windows – it makes music sound like a phone call.",
                  "Two Bluetooth headphones work best when your PC's Bluetooth is close to both."]:
            ctk.CTkLabel(tips, text="•  " + t, font=("Segoe UI", 11), text_color=MUTED,
                         anchor="w", justify="left", wraplength=760).pack(fill="x", padx=20, pady=2)
        ctk.CTkFrame(tips, height=12, fg_color="transparent").pack()

    def show(self, key):
        for k, p in self.pages.items():
            p.pack_forget()
            self.nav[k].configure(fg_color="transparent", text_color=MUTED,
                                  hover_color=CARD_HOVER, image=icon(k, MUTED, 16))
        self.pages[key].pack(fill="both", expand=True)
        self.nav[key].configure(fg_color=ACCENT, text_color="#ffffff", hover_color=ACCENT_HOVER,
                                image=icon(key, "#ffffff", 16))
        self.page = key
        if key == "routing":
            self.refresh_apps(force=True)

    def _regrid(self, force=False):
        w = self.grid_frame.winfo_width()
        cols = 3 if w > 1000 else 2 if w > 640 else 1
        if cols == self._cols and not force:
            return
        self._cols = cols
        for i in range(3):
            self.grid_frame.grid_columnconfigure(i, weight=1 if i < cols else 0, uniform="c" if i < cols else "")
        for i, card in enumerate(self.cards):
            card.grid(row=i // cols, column=i % cols, padx=6, pady=6, sticky="nsew")

    # -- devices --
    def device_state(self, name):
        d = self.cfg["devices"].setdefault(name, {})
        d.setdefault("enabled", kind_of(name) == "headphones")
        d.setdefault("delay", 0)
        d.setdefault("ear", "Both")
        d.pop("level", None)  # 1.1 kept its own level; 1.2 uses the real Windows volume
        return d

    def device_volume(self, dev_id):
        if dev_id not in self._vol_cache:
            try:
                self._vol_cache[dev_id] = winaudio.DeviceVolume(dev_id)
            except Exception:
                self._vol_cache[dev_id] = None
        return self._vol_cache[dev_id]

    # -- app routing --
    def route_rule(self, exe):
        return self.cfg["routes"].setdefault(exe, {"on": False, "device": None})

    def app_icon(self, path):
        if path not in self._icon_cache:
            try:
                img = winaudio.app_icon_image(path, 32)
                self._icon_cache[path] = ctk.CTkImage(img, size=(26, 26)) if img else None
            except Exception:
                self._icon_cache[path] = None
        return self._icon_cache[path]

    def app_name(self, path):
        if path not in self._name_cache:
            self._name_cache[path] = winaudio.app_display_name(path)
        return self._name_cache[path]

    def speaker_by_name(self, name):
        return next((s for s in self.speakers if s.name == name), None)

    def current_device_name(self, info):
        dev_id = self.router.get_device(next(iter(info["pids"]))) if info["pids"] else None
        dev_id = dev_id or self.default_id
        s = next((s for s in self.speakers if s.id == dev_id), None)
        return s.name if s else (self.speakers[0].name if self.speakers else "")

    def route_app(self, exe, device_name):
        rule = self.route_rule(exe)
        rule.update(on=True, device=device_name)
        self.save()
        for pid in self.app_rows[exe].info["pids"] if exe in self.app_rows else ():
            self._routed.pop(pid, None)
        self.refresh_apps()

    def unroute_app(self, exe):
        self.route_rule(exe)["on"] = False
        self.save()
        row = self.app_rows.get(exe)
        for pid in row.info["pids"] if row else ():
            self.router.set_device(pid, None)
            self._routed.pop(pid, None)

    def _apply_routes(self, sessions):
        for exe, info in sessions.items():
            rule = self.cfg["routes"].get(exe)
            if not rule or not rule.get("on"):
                continue
            dev = self.speaker_by_name(rule.get("device"))
            if not dev:
                continue  # its headphones are not connected right now
            for pid in info["pids"]:
                if self._routed.get(pid) != dev.id and self.router.set_device(pid, dev.id):
                    self._routed[pid] = dev.id

    def refresh_apps(self, force=False):
        try:
            sessions = winaudio.list_app_sessions([s.id for s in self.speakers], skip_pids={os.getpid()})
        except Exception:
            sessions = {}
        self._apply_routes(sessions)
        if self.page != "routing" and not force:
            return
        order = sorted(sessions, key=lambda e: (not sessions[e]["playing"], self.app_name(sessions[e]["path"]).lower()))
        if force or self._rows_stale or order != list(self.app_rows):
            for row in self.app_rows.values():
                row.destroy()
            self.app_rows = {}
            for exe in order:
                row = AppRow(self.app_list, self, exe, sessions[exe])
                row.pack(fill="x", pady=5)
                self.app_rows[exe] = row
            self._rows_stale = False
        else:
            for exe, row in self.app_rows.items():
                row.update_info(sessions[exe])
        if not sessions and self.router.available:
            self.routing_note.configure(text="No apps are playing sound right now. Start music in Spotify, "
                                             "a video in Chrome, or any app, and it appears here.")
            self.routing_note.pack(fill="x", padx=30, before=self.app_list)
        elif self.router.available:
            self.routing_note.pack_forget()

    def _sync_tick(self):
        """Every second: mirror real volumes; every 3 s (or live on App Routing) refresh apps."""
        self._ticks += 1
        for card in self.cards:
            card.sync()
        if self.page == "routing" or self._ticks % 3 == 0:
            self.refresh_apps()
        self.after(1000, self._sync_tick)

    def _scan(self):
        speakers = sc.all_speakers()
        default = sc.default_speaker()
        sig = (default.id, tuple(sorted(s.id for s in speakers)))
        return speakers, default.id, sig

    def _watch_devices(self):
        while True:
            time.sleep(3)
            try:
                _, _, sig = self._scan()
                if sig != self._dev_sig:
                    self.after(0, self.refresh_devices)
            except Exception:
                pass

    def refresh_devices(self, initial=False, force=False):
        try:
            speakers, default_id, sig = self._scan()
        except Exception:
            return
        if sig == self._dev_sig and not force:
            return
        old_default = self.default_id
        self._dev_sig, self.speakers, self.default_id = sig, speakers, default_id
        if not initial and old_default != default_id:
            self.engine.restart_capture()
        self._vol_cache = {}  # device objects go stale when devices change
        self._rows_stale = True  # app rows list the devices in their menus
        speakers = sorted(speakers, key=lambda s: (s.id != default_id, kind_of(s.name) != "headphones", s.name))
        for c in self.cards:
            c.destroy()
        self.cards = [DeviceCard(self.grid_frame, self, s, s.id == default_id) for s in speakers]
        self._regrid(force=True)
        if self.engine.running:
            self._sync_outputs()

    def _sync_outputs(self):
        ids = {s.id for s in self.speakers}
        for dev_id in list(self.engine.outputs):
            if dev_id not in ids or dev_id == self.default_id:
                self.engine.outputs.pop(dev_id).stop()
        self.engine.source_id = self.default_id
        for s in self.speakers:
            st = self.device_state(s.name)
            self.engine.set_output(s, st["enabled"], st["delay"], st["ear"])

    # -- actions --
    def start_sharing(self):
        self.engine.source_id = self.default_id
        self.engine.start()
        self._sync_outputs()

    def toggle_sharing(self):
        if self.engine.running:
            self.engine.stop()
            self.cfg["sharing"] = False
        else:
            self.start_sharing()
            self.cfg["sharing"] = True
        self.save()
        self.hero.draw()

    def test_tone(self):
        def run():
            t = np.arange(int(RATE * 1.2)) / RATE
            env = np.minimum(1, np.minimum(t / 0.05, (t[-1] - t) / 0.2))
            tone = (0.25 * env * (np.sin(2 * np.pi * 523.25 * t) * (t < 0.4)
                                  + np.sin(2 * np.pi * 659.25 * t) * ((t >= 0.4) & (t < 0.8))
                                  + np.sin(2 * np.pi * 783.99 * t) * (t >= 0.8))).astype(np.float32)
            try:
                sc.default_speaker().play(np.stack([tone, tone], 1), samplerate=RATE)
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    def _set_autostart_share(self, v):
        self.cfg["auto_start"] = v
        self.save()

    def _startup_lnk(self):
        return os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup",
                            f"{APP_NAME}.lnk")

    def _set_run_at_login(self, on):
        lnk = self._startup_lnk()
        if not on:
            try:
                os.remove(lnk)
            except OSError:
                pass
            return
        if getattr(sys, "frozen", False):
            target, args = sys.executable, ""
        else:
            target = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
            args = f'"{os.path.abspath(__file__)}"'
        ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:L);"
              "$s.TargetPath=$env:T;$s.Arguments=$env:A;$s.WorkingDirectory=$env:W;$s.Save()")
        env = dict(os.environ, L=lnk, T=target, A=args, W=os.path.dirname(target))
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env,
                       creationflags=0x08000000)

    def save(self):
        save_cfg(self.cfg)

    def save_later(self):
        if self._save_job:
            self.after_cancel(self._save_job)
        self._save_job = self.after(600, self.save)

    def _tick(self):
        on = self.engine.running
        self.status_dot.configure(fg_color=GREEN if on else FAINT)
        self.status_lbl.configure(text="ACTIVE" if on else "IDLE", text_color=TEXT if on else MUTED)
        if on != bool(self.hero.switch.get()):
            self.hero.switch.select() if on else self.hero.switch.deselect()
        self.hero.update_bars()
        self.after(80, self._tick)

    def on_close(self):
        self.save()
        self.engine.stop()
        self.destroy()


def already_running():
    """Single instance: if SoundShare is open, bring it to the front and exit."""
    import ctypes
    k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
    k32.CreateMutexW(None, False, "Local\\SoundShare.SingleInstance")
    if k32.GetLastError() != 183:  # ERROR_ALREADY_EXISTS
        return False
    hwnd = u32.FindWindowW(None, APP_NAME)
    if hwnd:
        u32.ShowWindow(hwnd, 9)  # SW_RESTORE
        u32.SetForegroundWindow(hwnd)
    return True


if __name__ == "__main__":
    if not already_running():
        try:  # own taskbar identity, so Windows groups and pins it as SoundShare
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("GTGowtham.SoundShare")
        except Exception:
            pass
        App().mainloop()
