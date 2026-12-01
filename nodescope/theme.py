"""Shared desktop colors, typography and Tk styles."""

import sys
import tkinter as tk
from tkinter import ttk


BG = "#F1F4F7"
WHITE = "#FFFFFF"
INK = "#17364F"
TEXT = "#223A4B"
MUTED = "#526B7B"
LINE = "#D5DFE6"
ACCENT = "#145E9C"
GREEN = "#14734F"
RED = "#B23842"
GREY = "#8497A2"


class Theme:
    def __init__(self, root):
        self.scale = max(1.0, float(root.tk.call("tk", "scaling")) * 0.75)
        self.family = "Microsoft YaHei UI" if sys.platform == "win32" else "PingFang SC"
        self.latin = "Segoe UI" if sys.platform == "win32" else "Helvetica Neue"
        self.mono = "Consolas" if sys.platform == "win32" else "Menlo"
        self.style = style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", font=self.font(13))
        for name, bg, fg, border, hover in (
            ("Primary", ACCENT, WHITE, ACCENT, "#104E83"),
            ("Light", WHITE, INK, LINE, "#EAF2F8"),
            ("Header", INK, WHITE, "#517188", "#294A62"),
            ("Quiet", WHITE, MUTED, WHITE, "#EEF3F6"),
            ("Danger", WHITE, RED, LINE, "#FAEBEC"),
        ):
            style.configure(
                name + ".TButton", background=bg, foreground=fg, bordercolor=border,
                lightcolor=bg, darkcolor=bg, relief="flat", borderwidth=1,
                focuscolor=fg, focusthickness=1, font=self.font(13),
                padding=(self.px(12), self.px(6)),
            )
            style.map(
                name + ".TButton", background=[("active", hover), ("pressed", hover)],
                bordercolor=[("focus", fg), ("active", border)], foreground=[("disabled", GREY)],
                lightcolor=[("active", hover)], darkcolor=[("active", hover)],
            )
        style.configure("Treeview", background=WHITE, fieldbackground=WHITE, foreground=TEXT,
                        rowheight=self.px(45), font=self.font(14), borderwidth=0,
                        relief="flat", indent=self.px(2))
        style.map("Treeview", background=[("selected", "#E3EFF9")],
                  foreground=[("selected", "#123F63")])
        style.configure("Treeview.Heading", background="#EAF0F4", foreground=MUTED,
                        relief="flat", borderwidth=0, font=self.font(12, True),
                        padding=(self.px(4), self.px(9)))
        style.map("Treeview.Heading", background=[("active", "#EAF0F4")])
        style.configure("TEntry", fieldbackground=WHITE, foreground=TEXT,
                        padding=self.px(6), bordercolor=LINE)
        style.map("TEntry", bordercolor=[("focus", ACCENT)])
        style.configure("TCheckbutton", background=WHITE, foreground=TEXT, font=self.font(12))
        style.map("TCheckbutton", background=[("active", WHITE)])

    def px(self, number):
        return round(number * self.scale)

    def font(self, size, bold=False, family=None):
        return (family or self.family, -self.px(size), "bold" if bold else "normal")

    def label(self, parent, text="", size=13, fg=TEXT, bg=None, bold=False, **kwargs):
        return tk.Label(parent, text=text, bg=bg or parent.cget("bg"), fg=fg,
                        font=self.font(size, bold), borderwidth=0, anchor="w", **kwargs)

    def button(self, parent, text, command, style="Light"):
        return ttk.Button(parent, text=text, command=command, style=style + ".TButton",
                          cursor="hand2", takefocus=True)

    def dot(self, root, color):
        size = self.px(16)
        im = tk.PhotoImage(master=root, width=size, height=size)
        center, radius = (size - 1) / 2, self.px(5)
        for y in range(size):
            pixels = [x for x in range(size) if (x - center) ** 2 + (y - center) ** 2 <= radius ** 2]
            if pixels:
                im.put(color, to=(pixels[0], y, pixels[-1]+1, y+1))
        return im

    def topology(self, parent, compact=False):
        """A single controller wired to two compute modules."""
        u = self.px
        width, height = (35, 35) if compact else (148, 68)
        bg = parent.cget("bg")
        canvas = tk.Canvas(parent, width=u(width), height=u(height), bg=bg,
                           highlightthickness=0, bd=0)
        def line(points, color, thickness=2):
            canvas.create_line(*[u(i) for i in points], fill=color, width=u(thickness))
        def rect(box, fill, border):
            canvas.create_rectangle(*[u(i) for i in box], fill=fill, outline=border, width=u(2))
        if compact:
            line([7, 17, 18, 17, 18, 7, 27, 7], "#84CEF7")
            line([18, 17, 18, 27, 27, 27], "#84CEF7")
            for x, y in ((5, 17), (27, 7), (27, 27)):
                rect([x-3, y-3, x+3, y+3], INK, "#B8E6FF")
        else:
            for y in (15, 51):
                line([54, 33, 80, 33, 80, y, 101, y], "#7F9FB4")
                rect([102, y-10, 136, y+10], "#E8F2F8", "#7194A9")
                line([108, y, 118, y], "#6E91A7")
                rect([126, y-1, 128, y+1], ACCENT, ACCENT)
            rect([6, 17, 54, 47], "#DCEEF9", ACCENT)
            line([8, 41, 52, 41], ACCENT, 1)
            line([30, 48, 30, 54], ACCENT)
            line([19, 55, 41, 55], ACCENT)
        return canvas
