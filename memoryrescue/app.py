"""The window: scan a card, look at what was found, save what you choose."""
import os
import queue
import shutil
import subprocess
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import previews, scanner
from .card import Card, CardError, is_on_card, list_cards, open_with_permission, unmount

CHECKED, UNCHECKED = "☑", "☐"
STATUS = {"whole": "Good", "likely": "Check it opens", "damaged": "Damaged"}
ALL_DATES = "All dates"
COLUMNS = (("name", "Name", 300), ("kind", "Type", 70), ("date", "Date", 150), ("size", "Size", 90),
           ("status", "Condition", 120))


def size_text(size):
    return f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{size / 1e6:.1f} MB" if size >= 1e5 else f"{size / 1e3:.0f} KB"


class App:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.stop = threading.Event()
        self.worker = None
        self.card = None
        self.device = None
        self.items = []
        self.chosen = set()  # indexes into items
        self.images = {}  # index -> PhotoImage, or None when there is no preview
        self.wanted = queue.LifoQueue()  # previews to make, latest first
        self.saved_to = None
        self.build()
        self.refresh()
        threading.Thread(target=self.make_previews, daemon=True).start()
        self.poll()

    def build(self):
        root = self.root
        root.title("MemoryRescue")
        root.geometry("960x680")
        root.minsize(820, 520)
        root.protocol("WM_DELETE_WINDOW", self.close)
        ttk.Style().configure("Files.Treeview", rowheight=70)
        main = ttk.Frame(root, padding=14)
        main.pack(fill="both", expand=True)

        top = ttk.Frame(main)
        top.pack(fill="x")
        ttk.Label(top, text="Card").pack(side="left")
        self.cards = ttk.Combobox(top, state="readonly", width=44)
        self.cards.pack(side="left", padx=8)
        self.cards.bind("<<ComboboxSelected>>", lambda _: self.update_buttons())
        self.refresh_button = ttk.Button(top, text="Refresh", command=self.refresh)
        self.refresh_button.pack(side="left")
        self.scan_button = ttk.Button(top, text="Scan", command=self.start_scan)
        self.scan_button.pack(side="right")

        bar = ttk.Frame(main)
        bar.pack(fill="x", pady=(12, 6))
        ttk.Label(bar, text="Show").pack(side="left")
        self.kind = ttk.Combobox(bar, state="readonly", width=12,
                                 values=("All files", "Videos", "Photos", "Sound", "Damaged"))
        self.kind.current(0)
        self.kind.pack(side="left", padx=8)
        self.date = ttk.Combobox(bar, state="readonly", width=22, values=(ALL_DATES,))
        self.date.current(0)
        self.date.pack(side="left")
        for box in (self.kind, self.date):
            box.bind("<<ComboboxSelected>>", lambda _: self.fill())
        self.none_button = ttk.Button(bar, text="Select None", command=lambda: self.choose_shown(False))
        self.none_button.pack(side="right")
        self.all_button = ttk.Button(bar, text="Select All Shown", command=lambda: self.choose_shown(True))
        self.all_button.pack(side="right", padx=8)

        # The bottom is packed before the list so it stays visible in a small window.
        bottom = ttk.Frame(main)
        bottom.pack(side="bottom", fill="x")
        self.bar = ttk.Progressbar(bottom, maximum=100)
        self.bar.pack(fill="x", pady=(10, 4))
        self.status = tk.StringVar()
        ttk.Label(bottom, textvariable=self.status, justify="left", wraplength=780).pack(anchor="w")
        row = ttk.Frame(bottom)
        row.pack(fill="x", pady=(10, 0))
        self.summary = tk.StringVar()
        ttk.Label(row, textvariable=self.summary).pack(side="left")
        self.save_button = ttk.Button(row, text="Save Selected…", command=self.start_save)
        self.save_button.pack(side="right")
        self.cancel_button = ttk.Button(row, text="Cancel", command=self.cancel)
        self.cancel_button.pack(side="right", padx=8)
        self.show_button = ttk.Button(row, text="Show Saved Files",
                                      command=lambda: subprocess.run(["open", self.saved_to]))
        self.show_button.pack(side="right")

        middle = ttk.Frame(main)
        middle.pack(fill="both", expand=True)
        self.table = ttk.Treeview(middle, columns=[c[0] for c in COLUMNS], style="Files.Treeview",
                                  selectmode="extended")
        self.table.heading("#0", text="")
        self.table.column("#0", width=160, stretch=False)
        for key, title, width in COLUMNS:
            self.table.heading(key, text=title, anchor="w")
            self.table.column(key, width=width, stretch=key == "name")
        scroll = ttk.Scrollbar(middle, command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.table.pack(side="left", fill="both", expand=True)
        self.table.bind("<Button-1>", self.click)
        self.table.bind("<space>", self.toggle_selected)
        self.blank = tk.PhotoImage(width=previews.WIDTH, height=64)

    # ----- choosing a card and scanning -----

    def refresh(self):
        self.found_cards = list_cards()
        self.cards["values"] = [f"{name} — {size_text(size)} ({device})" for device, name, size in self.found_cards]
        if self.found_cards:
            self.status.set("Choose the card to recover, then click Scan. The card is only read, never changed.")
        else:
            self.status.set("No cards found. Insert one and click Refresh.")
        self.cards.set("")
        if len(self.found_cards) == 1:
            self.cards.current(0)
        self.update_buttons()

    def start_scan(self):
        if self.items and not messagebox.askyesno("Scan again?", "The current list will be cleared."):
            return
        device = self.found_cards[self.cards.current()][0]
        self.clear()
        self.device = device

        def work():
            unmount(device)
            self.events.put(("progress", "Waiting for permission to read the card…", 0))
            self.card = Card(open_with_permission(device))
            return scanner.scan(self.card, self.report, self.stop.is_set)
        self.run(work, self.scanned)

    def clear(self):
        self.items, self.chosen = [], set()
        self.images.clear()
        self.saved_to = None
        if self.card:
            self.card.close()
            self.card = None
        self.fill()

    def scanned(self, result):
        self.items = result.items
        dates = sorted({i.date.strftime("%Y-%m-%d") for i in self.items if i.date}, reverse=True)
        self.date["values"] = (ALL_DATES, *dates)
        self.date.current(0)
        self.kind.current(0)
        text = f"Found {len(self.items)} files. Tick the ones you want, then click Save Selected."
        if result.lost_videos:
            text += f" {result.lost_videos} older videos can't be recovered: their footage was overwritten."
        if self.card.bad:
            text += f" {self.card.bad} parts of the card could not be read."
        self.status.set(text if self.items else "No photos or videos found on this card.")
        self.fill()

    # ----- the list -----

    def shown(self):
        kind, date = self.kind.get(), self.date.get()
        for n, item in enumerate(self.items):
            if kind == "Damaged" and item.status != "damaged" \
                    or kind in ("Videos", "Photos", "Sound") and item.kind != kind.rstrip("s") \
                    or date != ALL_DATES and (not item.date or item.date.strftime("%Y-%m-%d") != date):
                continue
            yield n, item

    def fill(self):
        self.table.delete(*self.table.get_children())
        for n, item in self.shown():
            self.table.insert("", "end", iid=str(n), text=f" {CHECKED if n in self.chosen else UNCHECKED}",
                              image=self.images.get(n) or self.blank,
                              values=(item.filename, item.kind,
                                      item.date.strftime("%Y-%m-%d %H:%M:%S") if item.date else "Unknown",
                                      size_text(item.size), STATUS[item.status]))
        self.update_buttons()

    def set_chosen(self, numbers, on):
        for n in numbers:
            (self.chosen.add if on else self.chosen.discard)(n)
            if self.table.exists(str(n)):
                self.table.item(str(n), text=f" {CHECKED if on else UNCHECKED}")
        self.update_buttons()

    def choose_shown(self, on):
        self.set_chosen([n for n, _ in self.shown()], on)

    def click(self, event):
        row = self.table.identify_row(event.y)
        if row and self.table.identify_column(event.x) == "#0" and not self.worker:
            self.set_chosen([int(row)], int(row) not in self.chosen)

    def toggle_selected(self, _):
        rows = [int(r) for r in self.table.selection()]
        if rows and not self.worker:
            self.set_chosen(rows, not all(r in self.chosen for r in rows))

    def update_buttons(self):
        busy = self.worker is not None
        for widget, on in ((self.scan_button, not busy and self.cards.current() >= 0),
                           (self.refresh_button, not busy),
                           (self.cancel_button, busy and not self.stop.is_set()),
                           (self.save_button, not busy and self.chosen),
                           (self.show_button, not busy and self.saved_to),
                           (self.all_button, not busy and self.items),
                           (self.none_button, not busy and self.chosen)):
            widget.state(["!disabled" if on else "disabled"])
        size = sum(self.items[n].size for n in self.chosen)
        self.summary.set(f"{len(self.chosen)} selected, {size_text(size)}" if self.chosen else "")

    # ----- previews: made in the background for the rows on screen -----

    def ask_for_previews(self):
        if not self.items or self.worker:
            return
        rows = self.table.get_children()
        if not rows:
            return
        first, last = self.table.yview()
        on_screen = rows[int(first * len(rows)):int(last * len(rows)) + 2]
        for row in reversed(on_screen):
            n = int(row)
            if n not in self.images:
                self.images[n] = None
                self.wanted.put((self.card, n, self.items[n]))

    def make_previews(self):
        while True:
            card, n, item = self.wanted.get()
            if card is not self.card:
                continue  # from an earlier scan
            try:
                data = previews.make(card, item)
            except (CardError, OSError):
                data = None
            if data:
                self.events.put(("preview", card, n, data))

    # ----- saving -----

    def start_save(self):
        parent = filedialog.askdirectory(title="Choose where to save the files")
        if not parent:
            return
        items = [self.items[n] for n in sorted(self.chosen)]
        size = sum(i.size for i in items)
        try:
            if is_on_card(parent, self.device):
                raise CardError("That folder is on the card you are recovering. Saving there could destroy "
                                "files you haven't saved yet. Choose another drive.")
            free = shutil.disk_usage(parent).free - scanner.SPARE
            if free < size:
                raise CardError(f"The selected files need {size_text(size)}, but that drive has only "
                                f"{size_text(max(free, 0))} to spare. Select fewer files or choose another drive.")
        except (CardError, OSError) as e:
            messagebox.showerror("Can't save there", str(e))
            return
        folder = os.path.join(parent, time.strftime("MemoryRescue %Y-%m-%d %H.%M.%S"))

        def work():
            try:
                return scanner.save(self.card, items, folder, self.report, self.stop.is_set)
            finally:
                self.events.put(("saved to", folder))

        def saved(count):
            self.status.set(f"Saved {count} files in {folder}\nOpen a few to check them before you use the card again.")
        self.run(work, saved)

    # ----- background work -----

    def run(self, work, finished):
        """Run work in a thread, then finished(result) here."""
        self.stop.clear()

        def target():
            try:
                self.events.put(("done", finished, work()))
            except scanner.Stopped:
                self.events.put(("failed", "Cancelled."))
            except Exception as e:
                self.events.put(("failed", str(e) or repr(e)))
        self.worker = threading.Thread(target=target, daemon=True)
        self.update_buttons()
        self.worker.start()

    def report(self, stage, fraction, found):
        if fraction == 0:
            self.started = time.time()
        text = f"{stage}: {100 * fraction:.0f}%"
        if stage != "Saving":
            text += f", {found} files found"
        if stage == "Scanning" and fraction > 0.02:
            left = (time.time() - self.started) * (1 - fraction) / fraction
            text += f", about {max(1, round(left / 60))} min left"
        self.events.put(("progress", text, fraction))

    def cancel(self):
        self.stop.set()
        self.status.set("Cancelling…")
        self.update_buttons()

    def poll(self):
        progress = None
        while not self.events.empty():
            kind, *data = self.events.get()
            if kind == "progress":
                progress = data
            elif kind == "preview":
                card, n, png = data
                if card is self.card:
                    self.images[n] = tk.PhotoImage(data=png)
                    if self.table.exists(str(n)):
                        self.table.item(str(n), image=self.images[n])
            elif kind == "saved to":
                self.saved_to = data[0] if os.path.isdir(data[0]) else None
            else:
                progress, self.worker = None, None
                self.bar["value"] = 0
                if kind == "done":
                    data[0](data[1])
                else:
                    self.status.set(data[0])
                self.update_buttons()
        if progress and not self.stop.is_set():
            self.status.set(progress[0])
            self.bar["value"] = 100 * progress[1]
        self.ask_for_previews()
        self.root.after(100, self.poll)

    def close(self):
        if self.worker:
            if not messagebox.askyesno("MemoryRescue is working", "Stop and quit?"):
                return
            self.stop.set()
            self.worker.join(5)
        self.root.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()
