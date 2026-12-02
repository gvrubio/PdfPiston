#!/usr/bin/env python3
"""PdfPiston: drop a PDF on the window (or on the .exe icon) and get  name.pistoned.pdf  next to it, much smaller.

The window is only a view: squeeze.py does the work and reports through a Reporter (steps, fractions, labels), the same state the
terminal version draws as text bars. Here that state drives a Tk canvas: a spinner, a piston rod pressing its head into a red
file that shrinks as the work advances, plus an ordinary bar for the current step. Press D (or tick "Details") for the technical view."""
import multiprocessing, os, subprocess, sys, threading, time, traceback, webbrowser

try: import tkinter as tk; from tkinter import filedialog, messagebox, ttk
except ImportError: sys.exit("PdfPiston needs Tk (python3-tk).")
try: from tkinterdnd2 import DND_FILES, TkinterDnD  # drag and drop
except ImportError: TkinterDnD = DND_FILES = None  # still works: click to choose, or drop files on the program icon

RED, STEEL, INK = "#c62828", "#8a9199", "#2b2f33"
OUT_SUFFIX = ".pistoned.pdf"
KOFI = "https://ko-fi.com/guillermovidal"

def out_path(src):
    """report.pdf -> report.pistoned.pdf, next to the original"""
    return os.path.splitext(src)[0] + OUT_SUFFIX

def hms(sec): return f"{int(sec // 60)}:{int(sec % 60):02d}"
def mb(b): return f"{b / 1048576:.1f} MB"

def show_in_folder(path):
    if sys.platform == "win32": subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    elif sys.platform == "darwin": subprocess.Popen(["open", "-R", path])
    else: subprocess.Popen(["xdg-open", os.path.dirname(path)])

def draw_piston(c, f, el, busy):
    """spinner | cylinder + rod ===| head | red file. f = overall fraction (None = unknown: the piston pumps), el = seconds, busy = a job is running"""
    c.delete("all"); w, h = int(c["width"]), int(c["height"]); cy = h // 2
    if f is None: f = 1 - abs(1 - (el / 1.5) % 2)  # triangle wave 0..1..0
    r, x0 = 15, 22
    c.create_oval(x0 - r, cy - r, x0 + r, cy + r, outline=INK, width=2)  # the spinner: a half-filled circle turning in quarter steps (◐◑◒◓)
    c.create_arc(x0 - r, cy - r, x0 + r, cy + r, start=90 * (int(el * 10) % 4 if busy else 0), extent=180, fill=INK, outline=INK)
    left, right = 62, w - 12                       # the cylinder (fixed) and the file (what is left of the track)
    c.create_rectangle(left, cy - 17, left + 64, cy + 17, outline=INK, width=2)
    head = left + 64 + (right - left - 64 - 40) * min(1.0, max(0.0, f))
    c.create_rectangle(left + 4, cy - 5, head, cy + 5, fill=STEEL, outline=INK)  # the rod
    c.create_rectangle(head, cy - 24, head + 8, cy + 24, fill=STEEL, outline=INK, width=2)  # the head
    if right > head + 12:  # the file: red, shrinking
        c.create_rectangle(head + 10, cy - 20, right, cy + 20, fill=RED, outline="#7f1d1d")
        if right - head > 70: c.create_text((head + 10 + right) / 2, cy, text="PDF", fill="white", font=("TkDefaultFont", 11, "bold"))

class App:
    def __init__(self, files):
        if sys.platform == "win32":
            try: import ctypes; ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp, not blurry-scaled, on high-resolution screens
            except Exception: pass
        self.root = TkinterDnD.Tk() if TkinterDnD else tk.Tk()
        self.root.title("PdfPiston")
        try: self.root.iconbitmap(os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "piston.ico"))
        except Exception: pass
        self.engine = None            # the squeeze module, imported in the background so the window appears at once
        self.queue, self.busy, self.P, self.t_job, self.finished, self.ready, self.rest = [], False, None, 0.0, False, False, 0.0
        self.extra, self.details, self.ppi = tk.BooleanVar(value=True), tk.BooleanVar(value=False), tk.StringVar(value="150")
        self.build(); self.fit()
        self.root.bind("<Key-d>", lambda e: self.toggle_details()); self.root.bind("<Key-D>", lambda e: self.toggle_details())
        if TkinterDnD:
            self.root.drop_target_register(DND_FILES); self.root.dnd_bind("<<Drop>>", self.on_drop)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        threading.Thread(target=self.load_engine, daemon=True).start()
        for f in files: self.add_files([f])
        self.tick()

    # ---------- layout
    def fit(self):
        """window size follows the screen scaling and is never narrower than its content"""
        r = self.root; r.update_idletasks(); s = max(1.0, r.winfo_fpixels("1i") / 96)
        w, h = max(int(640 * s), r.winfo_reqwidth()), max(int(470 * s), r.winfo_reqheight())
        r.geometry(f"{w}x{h}"); r.minsize(r.winfo_reqwidth(), r.winfo_reqheight())

    def build(self):
        r = self.root; pad = dict(padx=16)
        head = ttk.Frame(r); head.pack(fill="x", padx=16, pady=(12, 0))
        ttk.Label(head, text="PdfPiston", font=("TkDefaultFont", 20, "bold")).pack(side="left")
        ttk.Button(head, text="\u2615  Enjoying PdfPiston? Buy me a coffee", cursor="hand2", command=lambda: webbrowser.open(KOFI)).pack(side="right")
        self.drop = tk.Label(r, text="Drop PDF files here\nor click to choose", font=("TkDefaultFont", 12), height=3, relief="groove", bd=3, cursor="hand2")
        self.drop.pack(fill="x", padx=16, pady=8); self.drop.bind("<Button-1>", lambda e: self.choose())
        self.canvas = tk.Canvas(r, width=608, height=64, highlightthickness=0); self.canvas.pack(**pad)
        self.over = ttk.Label(r, text=""); self.over.pack(anchor="e", padx=20)       # overall percent + ETA, under the piston
        row = ttk.Frame(r); row.pack(fill="x", padx=16, pady=(4, 0))
        self.bar = ttk.Progressbar(row, maximum=100); self.bar.pack(side="left", fill="x", expand=True)
        self.step_lbl = ttk.Label(row, text="", width=34); self.step_lbl.pack(side="left", padx=(8, 0))
        self.status = ttk.Label(r, text="Loading…", wraplength=600, justify="left"); self.status.pack(anchor="w", padx=16, pady=(8, 0))
        opts = ttk.Frame(r); opts.pack(fill="x", padx=16, pady=6)
        ttk.Checkbutton(opts, text="Extra squeeze (slower)", variable=self.extra).pack(side="left")
        ttk.Label(opts, text="Max image ppi").pack(side="left", padx=(18, 4))  # pixels per printed inch: lower = smaller file, softer images
        ttk.Spinbox(opts, from_=0, to=1200, increment=10, width=5, textvariable=self.ppi).pack(side="left")
        ttk.Label(opts, text="(0 = no cap)", foreground="#666").pack(side="left", padx=(4, 0))
        more = ttk.Frame(r); more.pack(fill="x", padx=16, pady=(0, 6))  # own row: beside the options it got cut off on Windows
        ttk.Checkbutton(more, text="Details (D)", variable=self.details, command=self.apply_details).pack(side="left")
        self.show = ttk.Button(more, text="Show in folder", command=self.on_show); self.last_out = None
        self.log = tk.Text(r, height=10, font=("TkFixedFont", 9), state="disabled", wrap="none")  # technical view, hidden until asked for
        self.draw_idle()

    def apply_details(self):
        if self.details.get(): self.log.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        else: self.log.pack_forget()

    def toggle_details(self): self.details.set(not self.details.get()); self.apply_details()

    # ---------- input
    def choose(self):
        files = filedialog.askopenfilenames(title="Choose PDF files", filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")])
        if files: self.add_files(files)

    def on_drop(self, event):
        self.add_files(self.root.tk.splitlist(event.data))  # Tcl list: handles {paths with spaces}

    def add_files(self, files):
        for f in files:
            f = os.path.abspath(f)
            if not f.lower().endswith(".pdf") or not os.path.isfile(f): self.status.config(text=f"Skipped {os.path.basename(f)}: not a PDF file"); continue
            self.queue.append(f)
        self.next_job()

    def load_engine(self):
        import squeeze  # numpy, pikepdf...: a second or two; the window is already up
        class GuiReporter(squeeze.Reporter): pass  # state only: this window draws it
        self.engine, self.Reporter = squeeze, GuiReporter

    # ---------- jobs
    def next_job(self):
        if self.busy or not self.queue or self.engine is None: return
        src = self.queue.pop(0); self.busy, self.P, self.t_job = True, self.Reporter(), time.time()
        self.P.debug = self.details.get(); self.last_out = None; self.show.pack_forget()
        self.status.config(text=f"Squeezing {os.path.basename(src)}" + (f"   ({len(self.queue)} more waiting)" if self.queue else ""), foreground="")
        threading.Thread(target=self.run, args=(src, self.extra.get() and self.engine.EXTRA, self.read_ppi()), daemon=True).start()

    def read_ppi(self):
        """the ppi box as a number (0 = no cap); anything unreadable falls back to the default 150"""
        try: v = int(float(self.ppi.get()))
        except ValueError: v = 150
        v = min(1200, max(0, v)); self.ppi.set(str(v)); return v

    def run(self, src, extra, ppi):
        import logging, warnings
        eng, P, dst = self.engine, self.P, out_path(src); part = dst + ".part"
        warnings.showwarning = P._warn  # warnings and log records go to the details view
        h = logging.Handler(); h.emit = lambda rec: P._warn(f"{rec.name}: {rec.getMessage()}"); logging.getLogger().addHandler(h)
        try:
            old, new = eng.process(src, part, 0.03, ppi, P, extra)
            try: os.replace(part, dst)
            except PermissionError: raise eng.PistonError(f"{os.path.basename(dst)} is open in another program (a PDF viewer?). Close it and drop the file again.")
            self.result = ("ok", src, dst, old, new, time.time() - self.t_job)
        except eng.PistonError as e: self.result = ("error", src, str(e))
        except Exception as e:
            P.detail(traceback.format_exc()); self.result = ("error", src, f"{type(e).__name__}: {e}")
        finally:
            logging.getLogger().removeHandler(h)
            if os.path.exists(part):
                try: os.remove(part)
                except OSError: pass
            self.busy = False; self.finished = True

    def finish(self):
        self.finished = False; res = self.result; name = os.path.basename(res[1])
        if res[0] == "ok":
            _, src, dst, old, new, secs = res
            self.status.config(text=f"{name} → {os.path.basename(dst)}\n{mb(old)} → {mb(new)}  ({100 * (1 - new / old):.0f}% smaller)  in {hms(secs)}", foreground="#1b5e20")
            self.last_out = dst; self.show.pack(side="right"); self.rest = 1.0
        else: self.status.config(text=f"{name}: {res[2]}", foreground="#b71c1c"); self.rest = 0.0
        self.P = None; self.next_job()
        if not self.busy: self.over.config(text=""); self.step_lbl.config(text="")

    def on_show(self):
        if self.last_out: show_in_folder(self.last_out)

    def on_close(self):
        if self.busy and not messagebox.askyesno("PdfPiston", "A PDF is still being squeezed. Stop and quit?"): return
        os._exit(0)  # worker processes end with their parent

    # ---------- drawing (about 12 times a second, from the reporter's state: never blocks the work)
    def draw_idle(self): draw_piston(self.canvas, self.rest, 0.0, False)  # after a success the piston stays pressed: the file is squeezed

    def tick(self):
        if getattr(self, "finished", False): self.finish()
        if self.engine is not None and not self.ready:
            self.ready = True; self.status.config(text="Ready: drop a PDF."); self.next_job()  # files dropped while the engine loaded wait in the queue
        P = self.P
        if P is not None:
            el, o = time.time() - self.t_job, P.overall()
            draw_piston(self.canvas, o if P.si >= 0 else 0.0, el, True)
            self.over.config(text=f"{o * 100:.1f}%" + (f"   ETA {hms(el * (1 - o) / o)}" if o > 0.03 else ""))
            if P.si >= 0:
                f = P.frac
                if f is None:
                    if str(self.bar.cget("mode")) != "indeterminate": self.bar.config(mode="indeterminate"); self.bar.start(15)
                else:
                    if str(self.bar.cget("mode")) != "determinate": self.bar.stop(); self.bar.config(mode="determinate")
                    self.bar["value"] = f * 100
                self.step_lbl.config(text=("" if f is None else f"{f * 100:3.0f}%  ") + P.STEPS[P.si][1])
            if self.details.get(): self.refresh_details(P, el)
        elif not self.busy: self.draw_idle()
        self.root.after(80, self.tick)

    def refresh_details(self, P, el):
        marks = " ".join(f"✓{k} {P.spent[i]:.0f}s" if i in P.spent else f"▶{k} {(P.frac or 0) * 100:.0f}%" if i == P.si else f"·{k}" for i, (k, _, _) in enumerate(P.STEPS))
        text = f"steps: {marks}\nnow:   {P.label}\n" + "".join(f"{k}: {v}   " for k, v in P.info.items()) + "\n\n" + "\n".join(P.history[-200:])
        if text != getattr(self, "_shown", None):
            self._shown = text; self.log.config(state="normal"); self.log.delete("1.0", "end"); self.log.insert("end", text); self.log.see("end"); self.log.config(state="disabled")

def main():
    App([a for a in sys.argv[1:] if not a.startswith("-")]).root.mainloop()  # files dropped on the program icon arrive as arguments

if __name__ == "__main__":
    multiprocessing.freeze_support()  # when frozen into PdfPiston.exe, the worker processes start the same program: this makes them workers
    main()
