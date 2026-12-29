"""Eigenständiges Fenster für die sichere Ablage lokaler PDF-Bankdokumente."""
from pathlib import Path
from dataclasses import replace
from queue import Empty, Queue
from threading import Event, Thread
import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from portman_v10.application.document_sorter import DocumentSorter, SortCancelled, DuplicateDocument
from portman_v10.application.document_sorter_settings import SorterSettings


class DocumentSorterWindow:
    def __init__(self, root, sorter, source=None, settings_store=None):
        self.root, self.sorter = root, sorter
        self.queue, self.cancel = Queue(), Event()
        self.records, self.busy, self.closing = {}, False, False
        self.duplicates = {}
        self.context_key = None
        self.settings_store = settings_store
        self.settings_job = None
        self.poll_job = None
        source = source or Path.home()/"Desktop"/"history"
        settings = SorterSettings(str(source),str(source),True)
        settings_note = ""
        if settings_store is not None:
            try:
                settings = settings_store.load(settings)
            except ValueError as failure:
                settings_note = str(failure)
        self.source = tk.StringVar(value=settings.source)
        self.target_base = tk.StringVar(value=settings.target_base)
        self.recursive = tk.BooleanVar(value=settings.recursive)
        self.status = tk.StringVar(value=settings_note or "Zuerst die PDF-Vorschau erstellen. Es werden keine Originale verändert.")
        self.note = tk.StringVar(value="Ein Dokument auswählen, um seine Zuordnung zu prüfen oder zu korrigieren.")
        self.bank, self.kind, self.year = tk.StringVar(), tk.StringVar(), tk.StringVar()
        self.scan_source = None
        self.search_window = None
        root.title("Bankdokumente sortieren")
        root.geometry("1280x800")
        root.minsize(940,620)
        root.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style(root)
        style.configure("Title.TLabel", font=("Segoe UI",20,"bold"))
        style.configure("Treeview", rowheight=27)
        outer = ttk.Frame(root, padding=20)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0,weight=1)
        outer.rowconfigure(5,weight=1)
        ttk.Label(outer, text="Bankdokumente sortieren", style="Title.TLabel").grid(row=0,column=0,sticky="w")
        ttk.Label(outer, text="PDF-Inhalt lesen  →  Zuordnung prüfen  →  Kopien ablegen", padding=(0,4,0,14)).grid(row=1,column=0,sticky="w")
        paths = ttk.Frame(outer)
        paths.grid(row=2,column=0,sticky="ew")
        paths.columnconfigure(1,weight=1)
        self.controls = []
        for row, (title, variable) in enumerate((("Quellordner",self.source), ("Zielbasis",self.target_base))):
            ttk.Label(paths,text=title).grid(row=row,column=0,sticky="w",padx=(0,12),pady=4)
            entry = ttk.Entry(paths,textvariable=variable)
            entry.grid(row=row,column=1,sticky="ew",pady=4)
            button = ttk.Button(paths,text="Ordner wählen …",command=lambda v=variable:self.choose(v))
            button.grid(row=row,column=2,padx=(10,0))
            self.controls.extend((entry,button))
        ttk.Label(paths,text="Zielstruktur: Zielbasis / Bankdokumente / Bank / Dokumenttyp / Dokumentjahr").grid(row=2,column=1,sticky="w",pady=(4,8))
        tools = ttk.Frame(outer)
        tools.grid(row=3,column=0,sticky="ew",pady=(4,12))
        for text, command in (("1. Vorschau erstellen",self.scan), ("2. Alle erkannten kopieren",self.copy_ready),
                              ("Auswahl kopieren",self.copy_selection), ("Duplikate verschieben",self.move_duplicates),
                              ("PDF öffnen",self.open_pdf), ("Zielordner öffnen",self.open_target)):
            button = ttk.Button(tools,text=text,command=command)
            button.pack(side="left",padx=(0,8))
            self.controls.append(button)
        self.stop_button = ttk.Button(tools,text="Abbrechen",command=self.cancel.set,state="disabled")
        self.stop_button.pack(side="right")
        check = ttk.Checkbutton(outer,text="Auch Unterordner lesen · Archiv, dublikate, gelöscht und Verknüpfungen auslassen",variable=self.recursive)
        check.grid(row=4,column=0,sticky="w",pady=(0,8))
        self.controls.append(check)
        search_button = ttk.Button(outer, text="PDF-Textsuche …", command=self.show_search)
        search_button.grid(row=4, column=0, sticky="e", pady=(0, 8))
        self.controls.append(search_button)
        frame = ttk.Frame(outer)
        frame.grid(row=5,column=0,sticky="nsew")
        frame.rowconfigure(0,weight=1)
        frame.columnconfigure(0,weight=1)
        columns = ("source","duplicate","bank","kind","year","status","target")
        self.table = ttk.Treeview(frame,columns=columns,show="headings",selectmode="extended")
        for key,title,width in zip(columns,("Quelldatei","Duplikat","Bank","Dokumenttyp","Jahr","Status","Zielpfad / Ablage"),(240,155,130,210,65,140,330)):
            self.table.heading(key,text=title,anchor="center",command=lambda k=key:self.sort_column(k))
            self.table.column(key,width=width,minwidth=60,anchor="center",stretch=key in {"source","kind","target"})
        self.table.grid(row=0,column=0,sticky="nsew")
        vertical = ttk.Scrollbar(frame,orient="vertical",command=self.table.yview)
        vertical.grid(row=0,column=1,sticky="ns")
        horizontal = ttk.Scrollbar(frame,orient="horizontal",command=self.table.xview)
        horizontal.grid(row=1,column=0,sticky="ew")
        self.table.configure(yscrollcommand=vertical.set,xscrollcommand=horizontal.set)
        self.table.tag_configure("review",foreground="#a64b00")
        self.table.tag_configure("saved",foreground="#267247")
        self.table.tag_configure("error",foreground="#b3261e")
        self.table.tag_configure("duplicate",foreground="#72529a")
        self.table.bind("<<TreeviewSelect>>",self.select)
        self.table.bind("<Double-1>",lambda event:self.open_pdf())
        self.context_menu = tk.Menu(root,tearoff=False)
        self.context_menu.add_command(label="Löschen",command=self.delete_context_source)
        self.context_menu.add_command(label="Zeile kopieren",command=self.copy_context_row)
        self.table.bind("<Button-3>",self.show_context_menu)
        edit = ttk.LabelFrame(outer,text="Zuordnung der Auswahl korrigieren",padding=10)
        edit.grid(row=6,column=0,sticky="ew",pady=(12,8))
        for column,(title,var,width) in enumerate((("Bank",self.bank,25),("Dokumenttyp",self.kind,40),("Dokumentjahr",self.year,8))):
            ttk.Label(edit,text=title).grid(row=0,column=column,sticky="w")
            field = ttk.Entry(edit,textvariable=var,width=width)
            field.grid(row=1,column=column,sticky="ew",padx=(0,12),pady=4)
            edit.columnconfigure(column,weight=1 if column < 2 else 0)
            self.controls.append(field)
        button = ttk.Button(edit,text="Für Auswahl übernehmen",command=self.assign)
        button.grid(row=1,column=3,padx=4)
        self.controls.append(button)
        ttk.Label(edit,text="Mehrfachauswahl mit Strg/Umschalt. Unklare Dokumente erst nach vollständiger Zuordnung kopieren.").grid(row=2,column=0,columnspan=4,sticky="w",pady=(3,0))
        self.note_label = ttk.Label(outer,textvariable=self.note,wraplength=1150)
        self.note_label.grid(row=7,column=0,sticky="ew",pady=(0,8))
        self.progress = ttk.Progressbar(outer,mode="indeterminate")
        self.progress.grid(row=8,column=0,sticky="ew",pady=(2,6))
        ttk.Label(outer,textvariable=self.status).grid(row=9,column=0,sticky="w")
        ttk.Label(outer,text="Kopieren erhält Originale. Verschieben nur per Duplikate-Knopf oder Rechtsklick → Löschen (Ordner gelöscht).").grid(row=10,column=0,sticky="w",pady=(5,0))
        root.bind("<Configure>",lambda event:self.note_label.configure(wraplength=max(400,root.winfo_width()-60)) if event.widget is root else None)
        self.poll_job = root.after(100,self.poll)
        root.bind("<Destroy>",self.cancel_timers)
        if self.settings_store is not None:
            for variable in (self.source,self.target_base,self.recursive):
                variable.trace_add("write",self.schedule_settings_save)

    def schedule_settings_save(self,*args):
        if self.settings_job is not None:
            self.root.after_cancel(self.settings_job)
        self.settings_job = self.root.after(500,self.save_settings)

    def cancel_timers(self,event):
        if event.widget is not self.root:
            return
        for name in ("settings_job","poll_job"):
            job = getattr(self,name)
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
                setattr(self,name,None)

    def save_settings(self):
        if self.settings_job is not None:
            self.root.after_cancel(self.settings_job)
            self.settings_job = None
        if self.settings_store is None:
            return True
        try:
            settings = SorterSettings(self.source.get(),self.target_base.get(),self.recursive.get())
            self.settings_store.save(settings)
            return True
        except (OSError,ValueError) as failure:
            self.status.set(f"Einstellungen konnten nicht gespeichert werden: {failure}")
            return False

    def choose(self, variable, parent=None):
        path = filedialog.askdirectory(parent=parent or self.root,initialdir=variable.get(),title="Ordner auswählen")
        if path:
            variable.set(path)

    def target(self):
        if not self.target_base.get().strip():
            raise ValueError("Bitte eine Zielbasis auswählen.")
        return Path(self.target_base.get()).expanduser()/"Bankdokumente"

    def show_search(self):
        if self.search_window is not None:
            self.search_window.deiconify()
            self.search_window.lift()
            return
        window = self.search_window = tk.Toplevel(self.root)
        window.title("PDF-Textsuche")
        window.geometry("760x480")
        window.minsize(530, 300)
        window.protocol("WM_DELETE_WINDOW", window.withdraw)
        self.search_folder = tk.StringVar(master=window, value=self.source.get())
        self.search_pattern = tk.StringVar(master=window)
        self.search_recursive = tk.BooleanVar(master=window, value=True)
        self.search_status = tk.StringVar(master=window, value="Teiltext eingeben. Groß- und Kleinschreibung spielen keine Rolle.")
        frame = ttk.Frame(window, padding=12)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(3, weight=1)
        for row, (label, variable) in enumerate((("Suchordner", self.search_folder), ("Suchmuster", self.search_pattern))):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8))
            entry = ttk.Entry(frame, textvariable=variable)
            entry.grid(row=row, column=1, sticky="ew", pady=4)
            self.controls.append(entry)
        entry.bind("<Return>", lambda event: self.search())
        entry.focus_set()
        choose = ttk.Button(frame, text="Ordner wählen …", command=lambda: self.choose(self.search_folder, window))
        choose.grid(row=0, column=2, padx=(8, 0), sticky="ew")
        search = ttk.Button(frame, text="PDFs suchen", command=self.search)
        search.grid(row=1, column=2, padx=(8, 0), sticky="ew")
        recursive = ttk.Checkbutton(frame, text="Unterordner einbeziehen", variable=self.search_recursive)
        recursive.grid(row=2, column=1, sticky="w", pady=(2, 8))
        self.search_stop = ttk.Button(frame, text="Abbrechen", command=self.cancel.set, state="disabled")
        self.search_stop.grid(row=2, column=2, padx=(8, 0), sticky="ew")
        self.controls.extend((choose, search, recursive))
        self.search_table = ttk.Treeview(frame, columns=("name", "folder"), show="headings", selectmode="browse")
        self.search_table.heading("name", text="Datei")
        self.search_table.heading("folder", text="Ordner relativ zum Suchordner")
        self.search_table.grid(row=3, column=0, columnspan=3, sticky="nsew")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.search_table.yview)
        scrollbar.grid(row=3, column=3, sticky="ns")
        self.search_table.configure(yscrollcommand=scrollbar.set)
        self.search_table.bind("<Double-1>", self.open_search_hit)
        ttk.Label(frame, textvariable=self.search_status).grid(row=4, column=0, columnspan=4, sticky="w", pady=(6, 0))
        ttk.Label(frame, text="Doppelklick öffnet das PDF im Standardprogramm.").grid(row=5, column=0, columnspan=4, sticky="w")
        self.search_hits = {}

    def search(self):
        if self.busy:
            return
        pattern = self.search_pattern.get().strip()
        raw_folder = self.search_folder.get().strip()
        folder = Path(raw_folder).expanduser().absolute()
        if not raw_folder or not folder.is_dir() or not pattern:
            self.search_status.set("Bitte einen vorhandenen Ordner wählen und ein Suchmuster eingeben.")
            return
        recursive = self.search_recursive.get()
        self.search_hits.clear()
        self.search_table.delete(*self.search_table.get_children())
        self.set_busy(True)
        self.search_stop.configure(state="normal")
        self.search_status.set("PDFs werden durchsucht …")

        def run():
            count = hits = unreadable = no_text = 0
            outcome = "Suche abgeschlossen"
            try:
                for path, state in self.sorter.search_pdfs(folder, pattern, recursive, self.cancel):
                    count += 1
                    if state == "match":
                        hits += 1
                        self.queue.put(("search_hit", path, str(path.parent.relative_to(folder))))
                    elif state == "error":
                        unreadable += 1
                    elif state == "no_text":
                        no_text += 1
                    if count % 25 == 0:
                        self.queue.put(("search_progress", count, hits))
            except SortCancelled:
                outcome = "Suche abgebrochen"
            except Exception:
                outcome = "Suche konnte nicht abgeschlossen werden"
            self.queue.put(("search_done", f"{outcome} · {count} PDFs · {hits} Treffer · "
                                           f"{unreadable} nicht lesbar · {no_text} ohne Text"))

        Thread(target=run, daemon=True).start()

    def open_search_hit(self, event):
        key = self.search_table.identify_row(event.y)
        if self.search_table.identify_region(event.x, event.y) == "cell" and key in self.search_hits:
            self.open_path(self.search_hits[key])

    def _values(self, document, status, duplicate=None):
        info = document.assignment
        try:
            target = str(self.sorter.relative_folder(document)/document.source.name)
        except ValueError:
            target = "Zuordnung ergänzen"
        flag = "Ja – im Archiv" if duplicate and duplicate.archived else "Ja – weitere Quelle" if duplicate else "Nein"
        return (str(document.source.relative_to(self.scan_source)),flag,info.bank,info.document_type,info.year,status,target)

    def set_busy(self, busy):
        self.busy = busy
        for control in self.controls:
            control.configure(state="disabled" if busy else "normal")
        self.stop_button.configure(state="normal" if busy else "disabled")
        if busy:
            self.cancel.clear()
            self.progress.start(12)
        else:
            self.progress.stop()

    def scan(self):
        if self.busy:
            return
        self.save_settings()
        try:
            if not self.source.get().strip():
                raise ValueError("Bitte einen Quellordner wählen.")
            source, target = Path(self.source.get()).expanduser().resolve(), self.target()
            if not source.is_dir():
                raise ValueError("Der Quellordner existiert nicht.")
        except ValueError as failure:
            return messagebox.showerror("Vorschau",str(failure),parent=self.root)
        self.scan_source = source
        self.records.clear()
        self.duplicates.clear()
        self.table.delete(*self.table.get_children())
        self.set_busy(True)
        self.status.set("PDF-Dateien werden gelesen …")
        recursive = self.recursive.get()
        def run():
            count = skipped = 0
            self.sorter.begin_scan()
            try:
                paths = self.sorter.find_pdfs(source,target,recursive,self.cancel)
                for item in self.sorter.inspect_many(paths,target,self.cancel,progress=lambda n:self.queue.put(("checking",n))):
                    if self.cancel.is_set():
                        raise SortCancelled()
                    if item.error:
                        self.queue.put(("read_error",item.source))
                        continue
                    document = item.document
                    if document is None:
                        skipped += 1
                        if skipped % 25 == 0:
                            self.queue.put(("skipped",skipped))
                        continue
                    self.queue.put(("document",document,item.duplicate,False))
                    count += 1
                self.queue.put(("done",f"Vorschau fertig: {count} PDFs zu prüfen · {skipped} bereits kopierte ignoriert."))
            except SortCancelled:
                self.queue.put(("done",f"Abgebrochen: {count} PDFs in der Vorschau · {skipped} bereits kopierte übersprungen."))
            except Exception as failure:
                self.queue.put(("done",f"Einlesen nicht abgeschlossen: {failure}"))
        Thread(target=run,daemon=True).start()

    def select(self, event=None):
        chosen = self.table.selection()
        if chosen:
            document = self.records.get(chosen[0])
            if document:
                self.bank.set(document.assignment.bank)
                self.kind.set(document.assignment.document_type)
                self.year.set(document.assignment.year)
                duplicate = self.duplicates.get(chosen[0])
                self.note.set(document.assignment.note+(f" · Identischer Inhalt vorhanden: {duplicate.reference}" if duplicate else ""))

    def assign(self):
        if self.busy:
            return
        try:
            updates = {key:self.sorter.assign(self.records[key],self.bank.get(),self.kind.get(),self.year.get())
                       for key in self.table.selection() if key in self.records}
            for key,document in updates.items():
                self.records[key] = document
                self.table.item(key,values=self._values(document,"Bereit",self.duplicates.get(key)),tags=())
            self.note.set(f"{len(updates)} Zuordnungen übernommen. Originale bleiben unverändert.")
        except ValueError as failure:
            messagebox.showerror("Zuordnung",str(failure),parent=self.root)

    def copy_ready(self):
        self.copy_keys([key for key,document in self.records.items() if document.assignment.complete
                        and self.table.set(key,"status") not in {"Kopiert","Bereits vorhanden","Bereits kopiert","Verschoben","Nach gelöscht verschoben"}])

    def copy_selection(self):
        self.copy_keys(list(self.table.selection()))

    def show_context_menu(self,event):
        if self.busy:
            return
        key = self.table.identify_row(event.y)
        if key not in self.records:
            return
        self.context_key = key
        if key not in self.table.selection():
            self.table.selection_set(key)
        self.table.focus(key)
        try:
            self.context_menu.tk_popup(event.x_root,event.y_root)
        finally:
            self.context_menu.grab_release()

    def delete_context_source(self):
        if self.context_key in self.records:
            keys = list(self.table.selection())
            self._move_items(keys if self.context_key in keys else [self.context_key],"gelöscht")

    def copy_context_row(self):
        if self.context_key not in self.records or not self.table.exists(self.context_key):
            return
        values = self.table.item(self.context_key,"values")
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append("\t".join(str(value) for value in values))
            self.root.update_idletasks()
            self.status.set("Tabellenzeile in die Zwischenablage kopiert.")
        except tk.TclError:
            self.status.set("Die Tabellenzeile konnte nicht in die Zwischenablage kopiert werden.")

    def move_duplicates(self):
        self._move_items(list(self.duplicates),"dublikate")

    def _move_items(self,keys,folder):
        if self.busy:
            return
        if not keys:
            return messagebox.showinfo("Verschieben","Keine passenden Dateien vorhanden.",parent=self.root)
        if not self.scan_source or Path(self.source.get()).expanduser().resolve() != self.scan_source:
            return messagebox.showerror("Verschieben","Quellordner geändert. Bitte Vorschau neu erstellen.",parent=self.root)
        root = self.scan_source
        jobs = [(key,self.records[key],self.duplicates.get(key)) for key in keys if key in self.records]
        self.set_busy(True)
        self.status.set(f"{len(jobs)} Dateien werden nach {folder} verschoben …")
        def run():
            moved = errors = 0
            try:
                for key,document,duplicate in jobs:
                    if self.cancel.is_set():
                        raise SortCancelled()
                    try:
                        if folder == "dublikate":
                            if duplicate is None:
                                raise ValueError("Keine bestätigte Dublette. Bitte Vorschau neu erstellen.")
                            result = self.sorter.move_duplicate(duplicate,root,self.cancel)
                        else:
                            result = self.sorter.move_to_deleted(document,root,self.cancel)
                        self.queue.put(("moved",key,result,folder))
                        moved += 1
                    except SortCancelled:
                        raise
                    except Exception as failure:
                        errors += 1
                        self.queue.put(("move_error",key,str(failure)))
                prefix = "Fertig"
            except SortCancelled:
                prefix = "Abgebrochen"
            self.queue.put(("done",f"{prefix}: {moved} nach {folder} verschoben · {errors} Fehler. Keine endgültige Löschung."))
        Thread(target=run,daemon=True).start()

    def copy_keys(self, keys):
        if self.busy:
            return
        try:
            target = self.target()
            if not self.scan_source or Path(self.source.get()).expanduser().resolve() != self.scan_source:
                raise ValueError("Quellordner geändert. Bitte zuerst eine neue Vorschau erstellen.")
            documents = [(key,self.records[key]) for key in keys if key in self.records]
            if not documents:
                raise ValueError("Keine vollständig zugeordneten Dokumente zum Kopieren ausgewählt.")
            for key,document in documents:
                self.sorter.relative_folder(document)
        except ValueError as failure:
            return messagebox.showerror("Kopieren",str(failure),parent=self.root)
        self.set_busy(True)
        self.status.set(f"{len(documents)} Dokumente werden kopiert …")
        def run():
            copied = skipped = errors = 0
            self.sorter.begin_copy()
            try:
                for key,document in documents:
                    try:
                        result = self.sorter.copy(document,target,self.cancel)
                        copied += result.status == "Kopiert"
                        skipped += result.status == "Bereits vorhanden"
                        self.queue.put(("copied",key,result))
                    except SortCancelled:
                        raise
                    except Exception as failure:
                        errors += 1
                        self.queue.put(("copy_error",key,str(failure)))
                prefix = "Fertig"
            except SortCancelled:
                prefix = "Abgebrochen"
            self.queue.put(("done",f"{prefix}: {copied} kopiert · {skipped} bereits vorhanden · {errors} Fehler. Originale erhalten."))
        Thread(target=run,daemon=True).start()

    def poll(self):
        self.poll_job = None
        try:
            for _ in range(100):
                kind,*args = self.queue.get_nowait()
                if kind == "document":
                    document,duplicate,archived = args
                    key = str(len(self.records))
                    self.records[key] = document
                    if duplicate:
                        self.duplicates[key] = duplicate
                    ready = document.assignment.complete
                    status = "Bereits kopiert" if archived else "Bereit" if ready else "Prüfen"
                    tags = ("duplicate",) if duplicate else () if ready else ("review",)
                    self.table.insert("", "end",iid=key,values=self._values(document,status,duplicate),tags=tags)
                    if archived:
                        self.table.set(key,"target",str(duplicate.reference))
                    self.status.set(f"{len(self.records)} PDFs gelesen …")
                elif kind == "read_error":
                    self.table.insert("", "end",values=(str(args[0].relative_to(self.scan_source)),"Unbekannt","","","","Lesefehler","Keine Kopie; Vorschau erneut prüfen"),tags=("error",))
                elif kind == "skipped":
                    self.status.set(f"{args[0]} bereits kopierte PDFs übersprungen …")
                elif kind == "checking":
                    self.status.set(f"{args[0]} Dateien auf vorhandene Kopien geprüft …")
                elif kind == "copied":
                    key,result = args
                    self.table.set(key,"status",result.status)
                    self.table.set(key,"target",str(result.target))
                    self.table.item(key,tags=("saved",))
                    digest = self.records[key].digest
                    for other,document in self.records.items():
                        if document.digest == digest and not any(document.source.is_relative_to(self.scan_source/name) for name in ("dublikate","gelöscht")):
                            self.duplicates[other] = DuplicateDocument(document.source,digest,result.target,True)
                            self.table.set(other,"duplicate","Ja – im Archiv")
                elif kind == "moved":
                    key,result,folder = args
                    previous = self.records[key].source
                    self.records[key] = replace(self.records[key],source=result.target)
                    self.duplicates.pop(key,None)
                    self.table.set(key,"source",str(result.target.relative_to(self.scan_source)))
                    self.table.set(key,"duplicate","Ja – verschoben" if folder == "dublikate" else "Nicht mehr prüfen")
                    self.table.set(key,"status","Verschoben" if folder == "dublikate" else "Nach gelöscht verschoben")
                    self.table.set(key,"target",str(result.target))
                    self.table.item(key,tags=("saved",))
                    for other,duplicate in list(self.duplicates.items()):
                        if duplicate.reference == previous:
                            self.duplicates.pop(other,None)
                            self.table.set(other,"duplicate","Neu prüfen")
                elif kind == "move_error":
                    self.table.set(args[0],"status","Verschiebefehler")
                    self.table.set(args[0],"target",args[1])
                    self.table.item(args[0],tags=("error",))
                elif kind == "copy_error":
                    self.table.set(args[0],"status","Kopierfehler")
                    self.table.set(args[0],"target",args[1])
                    self.table.item(args[0],tags=("error",))
                elif kind == "search_hit":
                    path, folder = args
                    key = self.search_table.insert("", "end", values=(path.name, folder))
                    self.search_hits[key] = path
                elif kind == "search_progress":
                    self.search_status.set(f"{args[0]} PDFs durchsucht · {args[1]} Treffer …")
                elif kind == "search_done":
                    self.set_busy(False)
                    self.search_stop.configure(state="disabled")
                    self.search_status.set(args[0])
                elif kind == "done":
                    self.set_busy(False)
                    self.status.set(args[0])
        except Empty:
            pass
        if self.closing and not self.busy:
            self.root.destroy()
            return
        self.poll_job = self.root.after(15 if not self.queue.empty() else 100,self.poll)

    def sort_column(self, column):
        keys = sorted(self.table.get_children(),key=lambda key:self.table.set(key,column).casefold())
        for index,key in enumerate(keys):
            self.table.move(key,"",index)

    def open_pdf(self):
        selected = self.table.selection()
        if selected and selected[0] in self.records:
            self.open_path(self.records[selected[0]].source)

    def open_target(self):
        self.open_path(self.target())

    def open_path(self, path):
        try:
            os.startfile(str(path))
        except (OSError,AttributeError) as failure:
            messagebox.showerror("Öffnen",f"Datei oder Ordner konnte nicht geöffnet werden: {failure}",parent=self.root)

    def close(self):
        if not self.save_settings():
            messagebox.showwarning("Einstellungen",self.status.get(),parent=self.root)
        if self.busy:
            self.closing = True
            self.cancel.set()
            self.status.set("Vorgang wird beendet; vollständige Kopien und Originale bleiben erhalten …")
        else:
            self.root.destroy()


def main():
    from portman_v10.infrastructure.document_classifier import PdfDocumentClassifier
    from portman_v10.infrastructure.document_sorter_journal import SqliteCopyJournal
    from portman_v10.infrastructure.document_sorter_settings import JsonSorterSettingsStore

    root = tk.Tk()
    try:
        sorter = DocumentSorter(PdfDocumentClassifier(),SqliteCopyJournal())
    except Exception:
        messagebox.showerror("Start nicht möglich","PDF-Erkennung nicht verfügbar. Bitte die Parser-Installation der V10-Umgebung prüfen.",parent=root)
        root.destroy()
        return
    DocumentSorterWindow(root,sorter,settings_store=JsonSorterSettingsStore())
    root.mainloop()


if __name__ == "__main__":
    main()
