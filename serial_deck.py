#!/usr/bin/env python3
"""
Serial Deck
-----------
Design your own control panel for any serial device.

  * Buttons    send text to the COM port when clicked
  * Indicators glow when matching text arrives from the device
  * Layouts    save to / load from a .json file
  * Monitor    live TX / RX log with a manual send box

Setup:   pip install pyserial
Run:     python serial_deck.py

No hardware handy? Choose "Loopback (test)" in the port list. Everything you
send is echoed back, so you can try the whole app without a device.
"""
import json
import os
import queue
import re
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

try:
    import serial
    import serial.tools.list_ports
except ImportError:  # the app still runs in loopback mode
    serial = None

# --------------------------------------------------------------------------- #
#  Design tokens
# --------------------------------------------------------------------------- #
APP = "Serial Deck"
C = dict(
    bg="#0C0F16",        # canvas
    panel="#131822",     # bars and side panel
    mon="#0A0D13",       # monitor well
    raised="#1B2230",    # buttons, fields
    raised_hi="#262F42", # hover
    line="#283043",      # borders
    grid="#161C28",      # dot grid
    text="#E7EBF4",
    dim="#808CA3",
    faint="#475066",
)
ACCENTS = ["#7C8CFF", "#3DE0C2", "#FFB454", "#FF6B8B", "#62D0FF", "#B88CFF", "#A3E86A", "#FF8F5E"]
INK = "#0B0E14"

GRID = 20
MIN_W, MIN_H = 80, 40
FADE = 0.45  # seconds an indicator takes to fade out
LOOP = "Loopback (test)"
BAUDS = ["9600", "19200", "38400", "57600", "115200", "230400", "460800", "921600"]
ENDINGS = {"None": "", "LF (\\n)": "\n", "CR (\\r)": "\r", "CRLF (\\r\\n)": "\r\n"}
MODES = ["contains", "exact", "regex"]

FONT = FONT_B = FONT_S = FONT_M = FONT_T = None  # created once Tk exists


def make_fonts():
    global FONT, FONT_B, FONT_S, FONT_M, FONT_T
    fams = set(tkfont.families())

    def pick(options, default):
        return next((o for o in options if o in fams), default)

    ui = pick(["Segoe UI Variable Text", "Segoe UI", "SF Pro Text", "Helvetica Neue",
               "Inter", "Ubuntu", "DejaVu Sans"], "TkDefaultFont")
    mono = pick(["Cascadia Mono", "Consolas", "SF Mono", "Menlo", "JetBrains Mono",
                 "DejaVu Sans Mono"], "TkFixedFont")
    FONT = tkfont.Font(family=ui, size=10)
    FONT_B = tkfont.Font(family=ui, size=10, weight="bold")
    FONT_T = tkfont.Font(family=ui, size=13, weight="bold")
    FONT_S = tkfont.Font(family=mono, size=9)
    FONT_M = tkfont.Font(family=mono, size=10)


# --------------------------------------------------------------------------- #
#  Helpers
# --------------------------------------------------------------------------- #
def hex2rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def mix(a, b, t):
    """Blend colour a toward colour b by t (0..1)."""
    t = max(0.0, min(1.0, t))
    return "#%02x%02x%02x" % tuple(int(x + (y - x) * t) for x, y in zip(hex2rgb(a), hex2rgb(b)))


def rrect(cv, x1, y1, x2, y2, r, **kw):
    r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, **kw)


def fit(text, font, maxw):
    if font.measure(text) <= maxw:
        return text
    while text and font.measure(text + "…") > maxw:
        text = text[:-1]
    return text + "…"


_ESC = {"n": "\n", "r": "\r", "t": "\t", "0": "\0", "\\": "\\"}


def unescape(s):
    return re.sub(r"\\([nrt0\\])", lambda m: _ESC[m.group(1)], s)


def snap(v):
    return int(round(v / GRID)) * GRID


# --------------------------------------------------------------------------- #
#  Serial link (reader thread + loopback)
# --------------------------------------------------------------------------- #
class SerialLink:
    def __init__(self):
        self.q = queue.Queue()
        self.loop_q = queue.Queue()
        self.ser = None
        self.loop = False
        self.running = False
        self.thread = None
        self.lock = threading.Lock()

    @property
    def connected(self):
        return self.running

    def open(self, dev, baud):
        self.close()
        if dev == LOOP:
            self.loop, self.ser = True, None
        else:
            self.loop = False
            self.ser = serial.Serial(dev, baud, timeout=0.02, write_timeout=1)
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def write(self, data):
        if not self.running:
            raise IOError("Not connected")
        if self.loop:
            self.loop_q.put(data)
        else:
            with self.lock:
                self.ser.write(data)

    def close(self):
        self.running = False
        if self.thread:
            self.thread.join(timeout=0.5)
        if self.ser:
            try:
                self.ser.close()
            except Exception:
                pass
        self.ser = self.thread = None

    def _read(self):
        if self.loop:
            try:
                return self.loop_q.get(timeout=0.02)
            except queue.Empty:
                return b""
        return self.ser.read(self.ser.in_waiting or 1)

    def _run(self):
        buf, last = b"", time.monotonic()
        try:
            while self.running:
                chunk = self._read()
                now = time.monotonic()
                if chunk:
                    buf += chunk
                    last = now
                parts = re.split(rb"\r\n|\r|\n", buf)
                if len(parts) > 1:
                    for p in parts[:-1]:
                        if p:
                            self.q.put(("rx", p.decode("utf-8", "replace")))
                    buf = parts[-1]
                # a message with no line ending still counts once the line goes quiet
                if buf and now - last > 0.08:
                    self.q.put(("rx", buf.decode("utf-8", "replace")))
                    buf = b""
        except Exception as e:
            if self.running:
                self.running = False
                self.q.put(("err", f"Connection lost: {e}"))


# --------------------------------------------------------------------------- #
#  Layout item
# --------------------------------------------------------------------------- #
FIELDS = ["kind", "x", "y", "w", "h", "label", "color", "send", "match", "mode", "icase", "off", "hold"]


class Item:
    _n = 0

    def __init__(self, kind, x, y, w=None, h=None, **kw):
        self.kind, self.x, self.y = kind, int(x), int(y)
        btn = kind == "button"
        self.w = int(w or (140 if btn else 160))
        self.h = int(h or (60 if btn else 40))
        self.label = kw.get("label", "Button" if btn else "Indicator")
        self.color = kw.get("color", ACCENTS[0] if btn else ACCENTS[1])
        self.send = kw.get("send", "")
        self.match = kw.get("match", "")
        self.mode = kw.get("mode", "contains")
        self.icase = bool(kw.get("icase", False))
        self.off = kw.get("off", "")
        self.hold = int(kw.get("hold", 1500))
        # runtime state (never saved)
        self.level = 0.0
        self.latched = False
        self.lit_until = 0.0
        self.hover = False
        self.down = False
        self.uid = Item._n
        Item._n += 1

    def to_dict(self):
        return {k: getattr(self, k) for k in FIELDS}

    @staticmethod
    def from_dict(d):
        extra = {k: v for k, v in d.items() if k not in ("kind", "x", "y", "w", "h") and k in FIELDS}
        return Item(d["kind"], d["x"], d["y"], d.get("w"), d.get("h"), **extra)

    def copy(self):
        d = self.to_dict()
        d["x"] += GRID
        d["y"] += GRID
        return Item.from_dict(d)

    def _hit(self, pattern, line):
        if not pattern:
            return False
        if self.icase:
            pattern, line = pattern.lower(), line.lower()
        if self.mode == "exact":
            return line.strip() == pattern
        if self.mode == "regex":
            try:
                return re.search(pattern, line, re.I if self.icase else 0) is not None
            except re.error:
                return False
        return pattern in line

    def matches_on(self, line):
        return self._hit(self.match, line)

    def matches_off(self, line):
        return self._hit(self.off, line)


# --------------------------------------------------------------------------- #
#  Custom widgets
# --------------------------------------------------------------------------- #
class RoundBtn(tk.Canvas):
    def __init__(self, parent, text, command=None, kind="ghost", h=32, pad=16, bg=None):
        self.text, self.cmd, self.kind, self.pad = text, command, kind, pad
        self.hover = self.down = False
        self.base = bg or C["panel"]
        w = FONT_B.measure(text) + pad * 2
        super().__init__(parent, width=w, height=h, bg=self.base, highlightthickness=0, bd=0, cursor="hand2")
        self.bind("<Enter>", lambda e: self._set(hover=True))
        self.bind("<Leave>", lambda e: self._set(hover=False, down=False))
        self.bind("<ButtonPress-1>", lambda e: self._set(down=True))
        self.bind("<ButtonRelease-1>", self._release)
        self.draw()

    def _set(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        self.draw()

    def _release(self, e):
        was = self.down
        self._set(down=False)
        if was and 0 <= e.x <= self.winfo_width() and 0 <= e.y <= self.winfo_height() and self.cmd:
            self.cmd()

    def configure_btn(self, text=None, kind=None):
        if text is not None:
            self.text = text
            self.config(width=FONT_B.measure(text) + self.pad * 2)
        if kind is not None:
            self.kind = kind
        self.draw()

    def draw(self):
        self.delete("all")
        w, h = int(self["width"]), int(self["height"])
        if self.kind == "primary":
            fill = ACCENTS[0]
            fill = mix(fill, "#000000", .2) if self.down else mix(fill, "#ffffff", .16) if self.hover else fill
            fg = INK
        elif self.kind == "danger":
            fill = mix(self.base, ACCENTS[3], .38 if self.down else .28 if self.hover else .16)
            fg = ACCENTS[3]
        else:
            fill = C["line"] if self.down else C["raised_hi"] if self.hover else C["raised"]
            fg = C["text"]
        rrect(self, 1, 1, w - 1, h - 1, 10, fill=fill, outline="")
        self.create_text(w / 2, h / 2, text=self.text, font=FONT_B, fill=fg)


class Segmented(tk.Canvas):
    def __init__(self, parent, options, value, command, colors, bg):
        self.opts, self.val, self.cmd, self.colors = options, value, command, colors
        self.ws = [FONT_B.measure(o) + 34 for o in options]
        super().__init__(parent, width=sum(self.ws) + 8, height=36, bg=bg, highlightthickness=0, cursor="hand2")
        self.bind("<Button-1>", self.click)
        self.draw()

    def draw(self):
        self.delete("all")
        rrect(self, 0, 0, int(self["width"]), 36, 12, fill=C["raised"], outline=C["line"])
        x = 4
        for o, w in zip(self.opts, self.ws):
            on = o == self.val
            if on:
                rrect(self, x, 4, x + w, 32, 9, fill=self.colors[o], outline="")
            self.create_text(x + w / 2, 18, text=o, font=FONT_B, fill=INK if on else C["dim"])
            x += w

    def click(self, e):
        x = 4
        for o, w in zip(self.opts, self.ws):
            if x <= e.x < x + w:
                if o != self.val:
                    self.val = o
                    self.draw()
                    self.cmd(o)
                return
            x += w


def mk_entry(parent, var, width=28, mono=False):
    return tk.Entry(parent, textvariable=var, width=width, bg=C["raised"], fg=C["text"],
                    insertbackground=C["text"], relief="flat", highlightthickness=1,
                    highlightbackground=C["line"], highlightcolor=ACCENTS[0],
                    font=FONT_M if mono else FONT, selectbackground=ACCENTS[0], selectforeground=INK)


# --------------------------------------------------------------------------- #
#  Properties dialog
# --------------------------------------------------------------------------- #
class PropDialog(tk.Toplevel):
    def __init__(self, app, it):
        super().__init__(app.root)
        self.it, self.action, self.color = it, None, it.color
        self.configure(bg=C["panel"])
        self.title("Edit button" if it.kind == "button" else "Edit indicator")
        self.resizable(False, False)
        self.transient(app.root)

        f = tk.Frame(self, bg=C["panel"], padx=28, pady=24)
        f.pack()
        self.f, self.r = f, 0

        self.v_label = tk.StringVar(value=it.label)
        self.v_send = tk.StringVar(value=it.send)
        self.v_match = tk.StringVar(value=it.match)
        self.v_mode = tk.StringVar(value=it.mode)
        self.v_icase = tk.BooleanVar(value=it.icase)
        self.v_off = tk.StringVar(value=it.off)
        self.v_hold = tk.StringVar(value=str(it.hold))

        first = mk_entry(f, self.v_label)
        self.row("Label", first)
        if it.kind == "button":
            self.row("Send", mk_entry(f, self.v_send, mono=True),
                     "Use \\n \\r \\t for control characters. The line ending set in the top bar is added after.")
        else:
            self.row("When this arrives", mk_entry(f, self.v_match, mono=True))
            cb = ttk.Combobox(f, textvariable=self.v_mode, values=MODES, state="readonly",
                              style="D.TCombobox", width=12)
            self.row("Match", cb)
            ck = tk.Checkbutton(f, text="Ignore case", variable=self.v_icase, bg=C["panel"], fg=C["text"],
                                selectcolor=C["raised"], activebackground=C["panel"],
                                activeforeground=C["text"], font=FONT, highlightthickness=0, bd=0)
            self.row("", ck)
            self.row("Glow for (ms)", mk_entry(f, self.v_hold, width=10),
                     "0 keeps it lit until the text below arrives.")
            self.row("Turn off when", mk_entry(f, self.v_off, mono=True),
                     "Optional. Only used when the glow time is 0.")

        sw = tk.Frame(f, bg=C["panel"])
        self.swatches = []
        for c in ACCENTS:
            cv = tk.Canvas(sw, width=28, height=28, bg=C["panel"], highlightthickness=0, cursor="hand2")
            cv.pack(side="left", padx=2)
            cv.bind("<Button-1>", lambda e, c=c: self.pick(c))
            self.swatches.append((cv, c))
        self.row("Colour", sw)
        self.paint()

        bar = tk.Frame(f, bg=C["panel"])
        bar.grid(row=self.r, column=0, columnspan=2, sticky="ew", pady=(22, 0))
        RoundBtn(bar, "Delete", self.delete, "danger").pack(side="left")
        RoundBtn(bar, "Save", self.save, "primary", pad=22).pack(side="right")
        RoundBtn(bar, "Cancel", self.destroy).pack(side="right", padx=8)

        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Return>", lambda e: self.save())
        self.update_idletasks()
        x = app.root.winfo_rootx() + (app.root.winfo_width() - self.winfo_width()) // 2
        y = app.root.winfo_rooty() + (app.root.winfo_height() - self.winfo_height()) // 3
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        self.wait_visibility()
        self.grab_set()
        first.focus_set()
        first.select_range(0, "end")

    def row(self, text, widget, hint=None):
        tk.Label(self.f, text=text, bg=C["panel"], fg=C["dim"], font=FONT, anchor="w") \
            .grid(row=self.r, column=0, sticky="w", pady=7, padx=(0, 22))
        widget.grid(row=self.r, column=1, sticky="w" if not isinstance(widget, tk.Entry) else "ew",
                    ipady=5 if isinstance(widget, tk.Entry) else 0)
        self.r += 1
        if hint:
            tk.Label(self.f, text=hint, bg=C["panel"], fg=C["faint"], font=FONT_S if False else FONT,
                     anchor="w", wraplength=300, justify="left").grid(row=self.r, column=1, sticky="w", pady=(0, 4))
            self.r += 1

    def pick(self, c):
        self.color = c
        self.paint()

    def paint(self):
        for cv, c in self.swatches:
            cv.delete("all")
            if c == self.color:
                cv.create_oval(1, 1, 27, 27, outline=C["text"], width=2)
            cv.create_oval(6, 6, 22, 22, fill=c, outline="")

    def save(self):
        it = self.it
        it.label = self.v_label.get().strip() or it.label
        it.color = self.color
        if it.kind == "button":
            it.send = self.v_send.get()
        else:
            it.match = self.v_match.get()
            it.mode = self.v_mode.get()
            it.icase = self.v_icase.get()
            it.off = self.v_off.get()
            try:
                it.hold = max(0, int(self.v_hold.get()))
            except ValueError:
                it.hold = 1500
            it.latched, it.level = False, 0.0
        self.action = "save"
        self.destroy()

    def delete(self):
        self.action = "delete"
        self.destroy()


# --------------------------------------------------------------------------- #
#  Application
# --------------------------------------------------------------------------- #
class App:
    def __init__(self, root):
        self.root = root
        self.items, self.sel = [], None
        self.edit = False
        self.path, self.dirty = None, False
        self.drag = self.pressed = self.hovered = None
        self.autoscroll = True
        self.link = SerialLink()
        self.port_map = {}

        self.style()
        self.build()
        self.refresh_ports()
        self.sample_layout()
        self.set_mode("Run")
        self.update_title()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<Control-s>", lambda e: self.save())
        root.bind("<Control-o>", lambda e: self.open_file())
        self.loop()

    # ---- styling ---------------------------------------------------------- #
    def style(self):
        r = self.root
        st = ttk.Style()
        st.theme_use("clam")
        st.configure("D.TCombobox", fieldbackground=C["raised"], background=C["raised"], foreground=C["text"],
                     arrowcolor=C["dim"], bordercolor=C["line"], lightcolor=C["raised"], darkcolor=C["raised"],
                     selectbackground=C["raised"], selectforeground=C["text"], padding=6, relief="flat")
        st.map("D.TCombobox",
               fieldbackground=[("readonly", C["raised"]), ("disabled", C["panel"])],
               foreground=[("disabled", C["faint"])],
               bordercolor=[("focus", ACCENTS[0])],
               arrowcolor=[("hover", C["text"])],
               background=[("active", C["raised_hi"])])
        st.configure("D.Vertical.TScrollbar", troughcolor=C["mon"], background=C["raised_hi"],
                     bordercolor=C["mon"], lightcolor=C["raised_hi"], darkcolor=C["raised_hi"], width=8)
        st.layout("D.Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
            ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
        r.option_add("*TCombobox*Listbox.background", C["raised"])
        r.option_add("*TCombobox*Listbox.foreground", C["text"])
        r.option_add("*TCombobox*Listbox.selectBackground", ACCENTS[0])
        r.option_add("*TCombobox*Listbox.selectForeground", INK)
        r.option_add("*TCombobox*Listbox.font", FONT)
        r.option_add("*TCombobox*Listbox.borderWidth", 0)

    # ---- layout of the window -------------------------------------------- #
    def build(self):
        r = self.root
        r.configure(bg=C["bg"])
        r.geometry("1260x780")
        r.minsize(1000, 560)

        # top bar: connection
        top = tk.Frame(r, bg=C["panel"], height=62)
        top.pack(fill="x")
        top.pack_propagate(False)
        tk.Label(top, text=APP, bg=C["panel"], fg=C["text"], font=FONT_T).pack(side="left", padx=(22, 26))

        self.port_var = tk.StringVar()
        self.port_cb = ttk.Combobox(top, textvariable=self.port_var, state="readonly", width=30, style="D.TCombobox")
        self.port_cb.pack(side="left", padx=4)
        self.refresh_btn = RoundBtn(top, "Rescan", self.refresh_ports, pad=12)
        self.refresh_btn.pack(side="left", padx=4)

        self.baud_var = tk.StringVar(value="115200")
        self.baud_cb = ttk.Combobox(top, textvariable=self.baud_var, values=BAUDS, width=8, style="D.TCombobox")
        self.baud_cb.pack(side="left", padx=(12, 4))
        tk.Label(top, text="baud", bg=C["panel"], fg=C["dim"], font=FONT).pack(side="left", padx=(0, 10))

        self.ending_var = tk.StringVar(value="LF (\\n)")
        ttk.Combobox(top, textvariable=self.ending_var, values=list(ENDINGS), state="readonly", width=11,
                     style="D.TCombobox").pack(side="left", padx=4)
        tk.Label(top, text="line ending", bg=C["panel"], fg=C["dim"], font=FONT).pack(side="left", padx=(0, 14))

        self.conn_btn = RoundBtn(top, "Connect", self.toggle_connect, "primary", pad=20)
        self.conn_btn.pack(side="left", padx=4)
        self.dot = tk.Canvas(top, width=12, height=12, bg=C["panel"], highlightthickness=0)
        self.dot.pack(side="left", padx=(14, 6))
        self.status = tk.Label(top, text="Disconnected", bg=C["panel"], fg=C["dim"], font=FONT)
        self.status.pack(side="left")
        self.set_status("off")

        RoundBtn(top, "Save", self.save, "primary", pad=20).pack(side="right", padx=(4, 22))
        RoundBtn(top, "Open", self.open_file).pack(side="right", padx=4)
        tk.Frame(r, bg=C["line"], height=1).pack(fill="x")

        body = tk.Frame(r, bg=C["bg"])
        body.pack(fill="both", expand=True)

        # right: monitor
        mon = tk.Frame(body, bg=C["panel"], width=370)
        mon.pack(side="right", fill="y")
        mon.pack_propagate(False)
        tk.Frame(body, bg=C["line"], width=1).pack(side="right", fill="y")
        self.build_monitor(mon)

        # left: toolbar + canvas
        left = tk.Frame(body, bg=C["bg"])
        left.pack(side="left", fill="both", expand=True)
        bar = tk.Frame(left, bg=C["bg"], height=58)
        bar.pack(fill="x")
        bar.pack_propagate(False)
        self.seg = Segmented(bar, ["Run", "Edit"], "Run", self.set_mode,
                             {"Run": ACCENTS[1], "Edit": ACCENTS[2]}, C["bg"])
        self.seg.pack(side="left", padx=(22, 14), pady=11)
        self.tools = tk.Frame(bar, bg=C["bg"])
        RoundBtn(self.tools, "Add button", lambda: self.add("button"), bg=C["bg"]).pack(side="left", padx=4)
        RoundBtn(self.tools, "Add indicator", lambda: self.add("indicator"), bg=C["bg"]).pack(side="left", padx=4)
        self.hint = tk.Label(bar, text="", bg=C["bg"], fg=C["faint"], font=FONT)
        self.hint.pack(side="right", padx=22)

        self.cv = tk.Canvas(left, bg=C["bg"], highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)
        self.cv.bind("<ButtonPress-1>", self.on_press)
        self.cv.bind("<B1-Motion>", self.on_drag)
        self.cv.bind("<ButtonRelease-1>", self.on_release)
        self.cv.bind("<Motion>", self.on_motion)
        self.cv.bind("<Leave>", lambda e: self.set_hover(None))
        self.cv.bind("<Double-Button-1>", self.on_double)
        self.cv.bind("<Button-3>", self.on_context)
        self.cv.bind("<Button-2>", self.on_context)
        self.cv.bind("<Delete>", lambda e: self.delete_sel())
        self.cv.bind("<BackSpace>", lambda e: self.delete_sel())
        self.cv.bind("<Escape>", lambda e: self.select(None))
        self._cfg = None
        self.cv.bind("<Configure>", self.on_resize)

        self.menu = tk.Menu(self.root, tearoff=0, bg=C["raised"], fg=C["text"], bd=0, relief="flat",
                            activebackground=ACCENTS[0], activeforeground=INK, font=FONT)

    def build_monitor(self, mon):
        head = tk.Frame(mon, bg=C["panel"], height=58)
        head.pack(fill="x")
        head.pack_propagate(False)
        tk.Label(head, text="Monitor", bg=C["panel"], fg=C["text"], font=FONT_T).pack(side="left", padx=(20, 0))
        RoundBtn(head, "Clear", self.clear_log, pad=12, h=30).pack(side="right", padx=(4, 16))
        self.auto_btn = RoundBtn(head, "Autoscroll on", self.toggle_auto, pad=12, h=30)
        self.auto_btn.pack(side="right", padx=4)

        wrap = tk.Frame(mon, bg=C["mon"])
        wrap.pack(fill="both", expand=True, padx=14)
        self.mon = tk.Text(wrap, bg=C["mon"], fg=C["text"], font=FONT_M, relief="flat", bd=0, wrap="word",
                           padx=12, pady=10, insertwidth=0, state="disabled", cursor="arrow",
                           selectbackground=C["raised_hi"], highlightthickness=0, spacing1=2, spacing3=2)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.mon.yview, style="D.Vertical.TScrollbar")
        self.mon.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.mon.pack(side="left", fill="both", expand=True)
        self.mon.tag_configure("ts", foreground=C["faint"])
        self.mon.tag_configure("tx", foreground=ACCENTS[0])
        self.mon.tag_configure("rx", foreground=ACCENTS[1])
        self.mon.tag_configure("sys", foreground=C["dim"])
        self.mon.tag_configure("err", foreground=ACCENTS[3])
        self.mon.tag_configure("lab", font=FONT_B)

        send = tk.Frame(mon, bg=C["panel"], height=64)
        send.pack(fill="x")
        send.pack_propagate(False)
        self.send_var = tk.StringVar()
        e = mk_entry(send, self.send_var, width=10, mono=True)
        e.pack(side="left", fill="x", expand=True, padx=(14, 8), pady=16, ipady=6)
        e.bind("<Return>", lambda ev: self.manual_send())
        RoundBtn(send, "Send", self.manual_send, "primary", pad=18).pack(side="right", padx=(0, 14))

    # ---- monitor ---------------------------------------------------------- #
    def log(self, kind, text):
        t = self.mon
        t.configure(state="normal")
        ms = int(time.time() * 1000) % 1000
        t.insert("end", time.strftime("%H:%M:%S") + f".{ms:03d}  ", "ts")
        lab = {"tx": "TX  ", "rx": "RX  ", "sys": "    ", "err": "!   "}[kind]
        t.insert("end", lab, (kind, "lab"))
        t.insert("end", text + "\n", kind)
        if int(t.index("end-1c").split(".")[0]) > 3000:
            t.delete("1.0", "500.0")
        t.configure(state="disabled")
        if self.autoscroll:
            t.see("end")

    def clear_log(self):
        self.mon.configure(state="normal")
        self.mon.delete("1.0", "end")
        self.mon.configure(state="disabled")

    def toggle_auto(self):
        self.autoscroll = not self.autoscroll
        self.auto_btn.configure_btn("Autoscroll on" if self.autoscroll else "Autoscroll off")
        if self.autoscroll:
            self.mon.see("end")

    def manual_send(self):
        raw = self.send_var.get()
        if raw and self.transmit(raw):
            self.send_var.set("")

    # ---- connection ------------------------------------------------------- #
    def refresh_ports(self):
        self.port_map, vals = {}, []
        if serial:
            for p in sorted(serial.tools.list_ports.comports(), key=lambda p: p.device):
                d = f"{p.device}  {p.description}" if p.description and p.description != "n/a" else p.device
                vals.append(d)
                self.port_map[d] = p.device
        vals.append(LOOP)
        self.port_map[LOOP] = LOOP
        self.port_cb["values"] = vals
        if self.port_var.get() not in vals:
            self.port_var.set(vals[0])

    def set_status(self, state, text=None):
        col = {"off": C["faint"], "on": ACCENTS[1], "err": ACCENTS[3]}[state]
        self.dot.delete("all")
        if state == "on":
            self.dot.create_oval(0, 0, 12, 12, fill=mix(C["panel"], col, .3), outline="")
        self.dot.create_oval(3, 3, 9, 9, fill=col, outline="")
        self.status.config(text=text or {"off": "Disconnected", "on": "Connected", "err": "Error"}[state],
                           fg=C["text"] if state == "on" else C["dim"])

    def toggle_connect(self):
        if self.link.connected:
            self.disconnect()
            return
        disp = self.port_var.get()
        dev = self.port_map.get(disp, disp)
        try:
            baud = int(self.baud_var.get())
        except ValueError:
            self.log("err", "Baud rate must be a number, for example 115200.")
            return
        if dev != LOOP and serial is None:
            messagebox.showerror(APP, "pyserial is not installed.\n\nRun:  pip install pyserial\n\n"
                                      "You can still try the app with the Loopback (test) port.")
            return
        try:
            self.link.open(dev, baud)
        except Exception as e:
            self.log("err", f"Could not open {dev}: {e}")
            self.set_status("err", "Could not connect")
            return
        self.conn_btn.configure_btn("Disconnect", "danger")
        self.port_cb.config(state="disabled")
        self.baud_cb.config(state="disabled")
        self.set_status("on", "Loopback active" if dev == LOOP else f"{dev} at {baud}")
        self.log("sys", f"Connected to {dev}" + ("" if dev == LOOP else f" at {baud} baud"))

    def disconnect(self, note=True):
        self.link.close()
        self.conn_btn.configure_btn("Connect", "primary")
        self.port_cb.config(state="readonly")
        self.baud_cb.config(state="normal")
        self.set_status("off")
        if note:
            self.log("sys", "Disconnected")

    def transmit(self, raw):
        if not self.link.connected:
            self.log("sys", "Not connected. Choose a port and press Connect.")
            return False
        data = (unescape(raw) + ENDINGS.get(self.ending_var.get(), "")).encode("utf-8")
        try:
            self.link.write(data)
        except Exception as e:
            self.log("err", f"Send failed: {e}")
            return False
        self.log("tx", raw)
        return True

    # ---- main loop -------------------------------------------------------- #
    def loop(self):
        try:
            while True:
                kind, payload = self.link.q.get_nowait()
                if kind == "rx":
                    self.log("rx", payload)
                    self.feed(payload)
                elif kind == "err":
                    self.log("err", payload)
                    self.disconnect(note=False)
                    self.set_status("err", "Connection lost")
        except queue.Empty:
            pass
        self.animate()
        self.root.after(16, self.loop)

    def feed(self, line):
        now = time.monotonic()
        for it in self.items:
            if it.kind != "indicator":
                continue
            if it.matches_on(line):
                it.level = 1.0
                it.latched = it.hold <= 0
                it.lit_until = now + it.hold / 1000.0
                self.draw_item(it)
            elif it.latched and it.matches_off(line):
                it.latched = False
                it.lit_until = now
                self.draw_item(it)

    def animate(self):
        now = time.monotonic()
        for it in self.items:
            if it.kind == "indicator":
                if it.latched or now < it.lit_until:
                    new = 1.0 if (it.latched or now < it.lit_until) else it.level
                elif it.level > 0:
                    new = max(0.0, 1 - (now - it.lit_until) / FADE)
                else:
                    new = 0.0
            else:
                new = 1.0 if it.down else max(0.0, it.level - 0.06)
            new = round(new * 50) / 50
            if new != it.level:
                it.level = new
                self.draw_item(it)

    # ---- drawing ---------------------------------------------------------- #
    def on_resize(self, e):
        if self._cfg:
            self.root.after_cancel(self._cfg)
        self._cfg = self.root.after(60, self.redraw)

    def draw_grid(self):
        self.cv.delete("grid")
        if not self.edit:
            return
        w, h = self.cv.winfo_width(), self.cv.winfo_height()
        for x in range(GRID, w, GRID):
            for y in range(GRID, h, GRID):
                self.cv.create_rectangle(x, y, x + 1, y + 1, fill=C["faint"], outline="", tags="grid")
        self.cv.tag_lower("grid")

    def redraw(self):
        self._cfg = None
        self.cv.delete("all")
        self.draw_grid()
        for it in self.items:
            self.draw_item(it)
        if not self.items:
            w, h = self.cv.winfo_width(), self.cv.winfo_height()
            self.cv.create_text(w / 2, h / 2 - 12, text="This layout is empty", font=FONT_T, fill=C["dim"])
            self.cv.create_text(w / 2, h / 2 + 18, text="Switch to Edit, then add a button or an indicator.",
                                font=FONT, fill=C["faint"])

    def draw_item(self, it):
        cv, tag = self.cv, f"i{it.uid}"
        cv.delete(tag)
        x1, y1, x2, y2 = it.x, it.y, it.x + it.w, it.y + it.h
        cy = (y1 + y2) / 2
        col, lv, bg = it.color, it.level, C["bg"]
        strength = lv if it.kind == "indicator" else lv * 0.5
        if strength > 0.01:  # layered halo: faint outside, stronger near the body
            L = 10
            for i in range(L):
                e = (L - i) * 3
                t = strength * 0.22 * ((i + 1) / L) ** 1.5
                rrect(cv, x1 - e, y1 - e, x2 + e, y2 + e, 12 + e, fill=mix(bg, col, t), outline="",
                      tags=(tag, "glow"))
        tall = it.h >= 56
        if it.kind == "button":
            rrect(cv, x1, y1 + 3, x2, y2 + 3, 12, fill=mix(bg, "#000000", .45), outline="", tags=tag)
            hov = it.hover and not self.edit
            fill = mix(C["raised"], col, .25) if it.down else (C["raised_hi"] if hov else C["raised"])
            outline = mix(C["line"], col, max(lv * .9, .35 if hov else 0))
            rrect(cv, x1, y1, x2, y2, 12, fill=fill, outline=outline, width=1, tags=tag)
            rrect(cv, x1 + 14, cy - 10, x1 + 17, cy + 10, 2, fill=col, outline="", tags=tag)
            tx, maxw = x1 + 28, it.w - 42
            if tall and it.send:
                cv.create_text(tx, cy - 9, anchor="w", text=fit(it.label, FONT_B, maxw), font=FONT_B,
                               fill=C["text"], tags=tag)
                cv.create_text(tx, cy + 11, anchor="w", text=fit(it.send, FONT_S, maxw), font=FONT_S,
                               fill=C["dim"], tags=tag)
            else:
                cv.create_text(tx, cy, anchor="w", text=fit(it.label, FONT_B, maxw), font=FONT_B,
                               fill=C["text"], tags=tag)
        else:
            fill = mix(C["raised"], col, lv * .20)
            rrect(cv, x1, y1, x2, y2, min(12, it.h / 2), fill=fill, outline=mix(C["line"], col, lv * .95),
                  width=1, tags=tag)
            lx = x1 + 22
            if lv > .01:
                cv.create_oval(lx - 11, cy - 11, lx + 11, cy + 11, fill=mix(fill, col, lv * .30), outline="", tags=tag)
                cv.create_oval(lx - 8, cy - 8, lx + 8, cy + 8, fill=mix(fill, col, lv * .55), outline="", tags=tag)
            cv.create_oval(lx - 5, cy - 5, lx + 5, cy + 5, fill=mix(C["faint"], col, lv), outline="", tags=tag)
            tx, maxw = x1 + 42, it.w - 56
            lc = mix(C["dim"], C["text"], lv)
            if tall and it.match:
                cv.create_text(tx, cy - 9, anchor="w", text=fit(it.label, FONT_B, maxw), font=FONT_B, fill=lc, tags=tag)
                cv.create_text(tx, cy + 11, anchor="w", text=fit(it.match, FONT_S, maxw), font=FONT_S,
                               fill=C["faint"], tags=tag)
            else:
                cv.create_text(tx, cy, anchor="w", text=fit(it.label, FONT_B, maxw), font=FONT_B, fill=lc, tags=tag)
        if self.edit and it is self.sel:
            rrect(cv, x1 - 5, y1 - 5, x2 + 5, y2 + 5, 15, fill="", outline=ACCENTS[2], dash=(4, 3), tags=tag)
            rrect(cv, x2 - 6, y2 - 6, x2 + 6, y2 + 6, 3, fill=ACCENTS[2], outline="", tags=tag)
        cv.tag_lower("glow")
        cv.tag_lower("grid")

    # ---- mode ------------------------------------------------------------- #
    def set_mode(self, mode):
        self.edit = mode == "Edit"
        if self.edit:
            self.tools.pack(side="left", padx=4)
            self.hint.config(text="Drag to move. Pull the corner to resize. Double-click to edit.")
        else:
            self.tools.pack_forget()
            self.sel = None
            self.hint.config(text="Click buttons to send. Indicators glow when their text arrives.")
        self.cv.config(cursor="arrow")
        self.redraw()

    # ---- editing ---------------------------------------------------------- #
    def touch(self):
        self.dirty = True
        self.update_title()

    def update_title(self):
        name = os.path.basename(self.path) if self.path else "Untitled layout"
        self.root.title(f"{name}{' *' if self.dirty else ''}  -  {APP}")

    def select(self, it):
        old, self.sel = self.sel, it
        for x in (old, it):
            if x:
                self.draw_item(x)

    def free_spot(self, w, h):
        maxx = max(self.cv.winfo_width() - w - 40, 400)
        for y in range(GRID * 2, 2000, GRID):
            for x in range(GRID * 2, maxx, GRID):
                if not any(x < i.x + i.w + GRID and x + w + GRID > i.x and
                           y < i.y + i.h + GRID and y + h + GRID > i.y for i in self.items):
                    return x, y
        return 40, 40

    def add(self, kind):
        it = Item(kind, 0, 0)
        it.x, it.y = self.free_spot(it.w, it.h)
        self.items.append(it)
        self.sel = it
        self.redraw()
        self.edit_item(it, new=True)

    def edit_item(self, it, new=False):
        dlg = PropDialog(self, it)
        self.root.wait_window(dlg)
        if dlg.action == "delete" or (new and dlg.action != "save"):
            self.remove(it)
        elif dlg.action == "save" or new:
            self.touch()
            self.redraw()

    def remove(self, it):
        if it in self.items:
            self.items.remove(it)
        if self.sel is it:
            self.sel = None
        self.touch()
        self.redraw()

    def delete_sel(self):
        if self.edit and self.sel:
            self.remove(self.sel)

    # ---- mouse ------------------------------------------------------------ #
    def hit(self, x, y):
        for it in reversed(self.items):
            if it.x <= x <= it.x + it.w and it.y <= y <= it.y + it.h:
                return it
        return None

    def in_handle(self, it, e):
        return it.x + it.w - 16 <= e.x <= it.x + it.w + 6 and it.y + it.h - 16 <= e.y <= it.y + it.h + 6

    def on_press(self, e):
        self.cv.focus_set()
        it = self.hit(e.x, e.y)
        if self.edit:
            if it and it is self.sel and self.in_handle(it, e):
                self.drag = ("resize", it)
            elif it:
                self.items.remove(it)
                self.items.append(it)
                self.select(it)
                self.redraw()
                self.drag = ("move", it, e.x - it.x, e.y - it.y)
            else:
                self.select(None)
        elif it:
            if it.kind == "button":
                it.down, it.level = True, 1.0
                self.pressed = it
                self.draw_item(it)
            else:  # clicking a lit indicator clears it
                it.latched = False
                it.lit_until = time.monotonic()

    def on_drag(self, e):
        if not self.drag:
            return
        it = self.drag[1]
        if self.drag[0] == "move":
            it.x = max(0, snap(e.x - self.drag[2]))
            it.y = max(0, snap(e.y - self.drag[3]))
        else:
            it.w = max(MIN_W, snap(e.x - it.x))
            it.h = max(MIN_H, snap(e.y - it.y))
        self.touch()
        self.draw_item(it)

    def on_release(self, e):
        if self.drag:
            self.drag = None
            self.redraw()
        if self.pressed:
            it, self.pressed = self.pressed, None
            it.down = False
            if self.hit(e.x, e.y) is it:
                self.transmit(it.send)
            self.draw_item(it)

    def set_hover(self, it):
        if it is self.hovered:
            return
        old, self.hovered = self.hovered, it
        for x in (old, it):
            if x:
                x.hover = x is it
                self.draw_item(x)

    def on_motion(self, e):
        it = self.hit(e.x, e.y)
        if self.edit:
            cur = "fleur" if it else "arrow"
            if it and it is self.sel and self.in_handle(it, e):
                cur = "bottom_right_corner"
            try:
                self.cv.config(cursor=cur)
            except tk.TclError:
                self.cv.config(cursor="fleur")
            return
        self.set_hover(it if it and it.kind == "button" else None)
        self.cv.config(cursor="hand2" if it else "arrow")

    def on_double(self, e):
        it = self.hit(e.x, e.y)
        if self.edit and it:
            self.edit_item(it)

    def on_context(self, e):
        it = self.hit(e.x, e.y)
        if not (self.edit and it):
            return
        self.select(it)
        m = self.menu
        m.delete(0, "end")
        m.add_command(label="Edit", command=lambda: self.edit_item(it))
        m.add_command(label="Duplicate", command=lambda: self.duplicate(it))
        m.add_separator()
        m.add_command(label="Delete", command=lambda: self.remove(it))
        m.tk_popup(e.x_root, e.y_root)

    def duplicate(self, it):
        c = it.copy()
        self.items.append(c)
        self.sel = c
        self.touch()
        self.redraw()

    # ---- files ------------------------------------------------------------ #
    def sample_layout(self):
        self.items = [
            Item("button", 40, 40, label="LED on", send="LED ON", color=ACCENTS[1]),
            Item("button", 200, 40, label="LED off", send="LED OFF", color=ACCENTS[3]),
            Item("button", 360, 40, label="Status", send="STATUS?", color=ACCENTS[0]),
            Item("indicator", 40, 140, 180, 60, label="LED", match="LED ON", off="LED OFF", hold=0, color=ACCENTS[1]),
            Item("indicator", 260, 140, 180, 60, label="Heartbeat", match="STATUS", hold=1200, color=ACCENTS[2]),
        ]
        self.dirty = False

    def save(self, force_dialog=False):
        path = self.path
        if force_dialog or not path:
            path = filedialog.asksaveasfilename(defaultextension=".json", initialfile="my_layout.json",
                                                filetypes=[("Serial Deck layout", "*.json")])
        if not path:
            return False
        disp = self.port_var.get()
        data = {
            "app": APP, "version": 1,
            "settings": {"port": self.port_map.get(disp, disp), "baud": self.baud_var.get(),
                         "line_ending": self.ending_var.get()},
            "items": [i.to_dict() for i in self.items],
        }
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except OSError as e:
            messagebox.showerror(APP, f"Could not save the layout:\n{e}")
            return False
        self.path, self.dirty = path, False
        self.update_title()
        self.log("sys", f"Saved {os.path.basename(path)}")
        return True

    def open_file(self):
        if not self.confirm_discard():
            return
        path = filedialog.askopenfilename(filetypes=[("Serial Deck layout", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            items = [Item.from_dict(d) for d in data["items"]]
        except (OSError, ValueError, KeyError, TypeError) as e:
            messagebox.showerror(APP, f"That file is not a valid layout:\n{e}")
            return
        s = data.get("settings", {})
        if not self.link.connected:
            if s.get("baud"):
                self.baud_var.set(str(s["baud"]))
            for disp, dev in self.port_map.items():
                if dev == s.get("port"):
                    self.port_var.set(disp)
        if s.get("line_ending") in ENDINGS:
            self.ending_var.set(s["line_ending"])
        self.items, self.sel, self.path, self.dirty = items, None, path, False
        self.update_title()
        self.redraw()
        self.log("sys", f"Loaded {os.path.basename(path)}")

    def confirm_discard(self):
        if not self.dirty:
            return True
        ans = messagebox.askyesnocancel(APP, "Save changes to this layout first?")
        if ans is None:
            return False
        return self.save() if ans else True

    def on_close(self):
        if self.confirm_discard():
            self.link.close()
            self.root.destroy()


def main():
    try:  # crisp text on Windows high-DPI screens
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    make_fonts()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
