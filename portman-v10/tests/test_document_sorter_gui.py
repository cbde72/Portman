from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch

try:
    import tkinter as tk
except ImportError:
    tk = None

from portman_v10.application.document_sorter import DocumentSorter
from portman_v10.infrastructure.document_classifier import PdfDocumentClassifier
from portman_v10.infrastructure.document_sorter_journal import SqliteCopyJournal
from test_document_sorter import make_pdf

if tk is not None:
    from portman_v10.document_sorter_gui import DocumentSorterWindow


@unittest.skipIf(tk is None,"Tkinter ist in dieser Python-Umgebung nicht installiert.")
class DocumentSorterGuiTests(unittest.TestCase):
    def test_pdf_text_search_lists_hits_and_opens_clicked_file(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            nested = folder / "Unterordner"
            nested.mkdir()
            make_pdf(folder / "Datei.PDF", "ENTGELT\nMonat")
            make_pdf(nested / "Datei.PDF", "Entgelt Monat")
            make_pdf(folder / "Entgelt Monat.pdf", "Anderer Inhalt")
            (folder / "defekt.pdf").write_bytes(b"Ungueltig")
            try:
                root = tk.Tk()
            except tk.TclError:
                self.skipTest("Keine grafische Anzeige verfügbar.")
            root.withdraw()
            try:
                gui = DocumentSorterWindow(root, DocumentSorter(PdfDocumentClassifier()), folder)
                gui.show_search()
                gui.search_pattern.set("entgelt monat")
                for recursive, expected_hits in ((False, 1), (True, 2)):
                    gui.search_recursive.set(recursive)
                    gui.search()
                    deadline = time.monotonic() + 8
                    while gui.busy and time.monotonic() < deadline:
                        root.update()
                        time.sleep(.01)
                    self.assertFalse(gui.busy)
                    self.assertEqual(len(gui.search_table.get_children()), expected_hits)
                    self.assertIn("1 nicht lesbar", gui.search_status.get())
                root.update()
                key = next(key for key, path in gui.search_hits.items() if path.parent == nested)
                x, y, _, _ = gui.search_table.bbox(key, "name")
                with patch.object(gui, "open_path") as opened:
                    gui.open_search_hit(SimpleNamespace(x=x + 5, y=y + 5))
                    opened.assert_called_once_with(nested / "Datei.PDF")
            finally:
                root.destroy()

    def test_settings_are_saved_automatically_and_restored_in_new_window(self):
        from types import SimpleNamespace as NS
        from portman_v10.infrastructure.document_sorter_settings import JsonSorterSettingsStore
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            store = JsonSorterSettingsStore(folder/'einstellungen.json')
            try:
                root = tk.Tk()
            except tk.TclError:
                self.skipTest('Keine grafische Anzeige verfügbar.')
            root.withdraw()
            try:
                gui = DocumentSorterWindow(root,DocumentSorter(NS(classify=lambda path:None)),folder/'history',store)
                gui.source.set(str(folder/'andere Quelle'))
                gui.target_base.set(str(folder/'mein Ziel Ä'))
                gui.recursive.set(False)
                deadline = time.monotonic()+3
                while not store.path.exists() and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                self.assertTrue(store.path.exists(),'Geänderte Einstellungen müssen automatisch gespeichert werden.')
                with patch.object(store,'save',side_effect=OSError('synthetischer Speicherfehler')):
                    self.assertFalse(gui.save_settings())
                    self.assertIn('nicht gespeichert',gui.status.get())
                gui.close()
            finally:
                try:
                    root.destroy()
                except tk.TclError:
                    pass
            root = tk.Tk()
            root.withdraw()
            try:
                restored = DocumentSorterWindow(root,DocumentSorter(NS(classify=lambda path:None)),folder/'Standard',JsonSorterSettingsStore(store.path))
                self.assertEqual(restored.source.get(),str(folder/'andere Quelle'))
                self.assertEqual(restored.target_base.get(),str(folder/'mein Ziel Ä'))
                self.assertFalse(restored.recursive.get())
                restored.close()
            finally:
                try:
                    root.destroy()
                except tk.TclError:
                    pass

    def test_scan_edit_copy_and_repeat_preserve_source(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp)/"history"
            source.mkdir()
            make_pdf(source/"erkannt.pdf","comdirect\nFinanzreport Nr. 1 per 31.12.2025\nSynthetisches Testdokument, keine echten Kontodaten.")
            make_pdf(source/"unbekannt.pdf","Testdokument ohne Bankzuordnung\nNur synthetischer Text")
            try:
                root = tk.Tk()
            except tk.TclError:
                self.skipTest("Keine grafische Anzeige für den Tkinter-Fenstertest verfügbar.")
            root.withdraw()
            try:
                gui = DocumentSorterWindow(root,DocumentSorter(PdfDocumentClassifier(),SqliteCopyJournal()),source)
                def complete():
                    deadline = time.monotonic()+15
                    while gui.busy and time.monotonic() < deadline:
                        root.update()
                        time.sleep(.01)
                    self.assertFalse(gui.busy,"Hintergrundvorgang muss abschließen.")
                gui.scan()
                complete()
                self.assertEqual(len(gui.records),2)
                ready = [key for key,document in gui.records.items() if document.assignment.complete]
                self.assertEqual(len(ready),1)
                self.assertFalse((source/"Bankdokumente").exists(),"Eine Vorschau darf nichts kopieren.")
                gui.copy_ready()
                complete()
                self.assertEqual(gui.table.set(ready[0],"status"),"Kopiert")
                unknown = next(key for key in gui.records if key not in ready)
                gui.table.selection_set(unknown)
                gui.select()
                gui.bank.set("Testbank")
                gui.kind.set("Sonstiges")
                gui.year.set("2024")
                gui.assign()
                self.assertEqual(gui.table.set(unknown,"status"),"Bereit")
                gui.copy_selection()
                complete()
                self.assertTrue((source/"Bankdokumente"/"Testbank"/"Sonstiges"/"2024"/"unbekannt.pdf").is_file())
                gui.copy_selection()
                complete()
                self.assertEqual(gui.table.set(unknown,"status"),"Bereits vorhanden")
                self.assertEqual(len(list(source.glob("*.pdf"))),2)
                self.assertEqual(len(list((source/"Bankdokumente").rglob("*.pdf"))),2)
                with patch("portman_v10.document_sorter_gui.messagebox.showerror") as error:
                    gui.year.set("../2024")
                    gui.assign()
                    error.assert_called_once()
                gui.sorter = DocumentSorter(PdfDocumentClassifier(),SqliteCopyJournal())
                with patch.object(gui.sorter.classifier,'classify',wraps=gui.sorter.classifier.classify) as classify:
                    gui.scan()
                    complete()
                    self.assertEqual(len(gui.records),0,"Nach Neustart werden bereits kopierte Originale aus der Vorschau ausgeschlossen.")
                    self.assertEqual(len(gui.duplicates),0)
                    self.assertIn("2 bereits kopierte ignoriert",gui.status.get())
                    classify.assert_not_called()
                    make_pdf(source/'neu.pdf','Neues synthetisches Dokument ohne Bankzuordnung')
                    gui.scan()
                    complete()
                    self.assertEqual([document.source.name for document in gui.records.values()],['neu.pdf'])
                    self.assertIn("2 bereits kopierte ignoriert",gui.status.get())
                    classify.assert_called_once()
            finally:
                root.destroy()

    def test_duplicates_button_and_right_click_move_without_permanent_deletion(self):
        from types import SimpleNamespace as NS
        with TemporaryDirectory() as tmp:
            source = Path(tmp)/'history'
            source.mkdir()
            make_pdf(source/'a.pdf','comdirect\nFinanzreport Nr. 1 per 31.12.2025\nSynthetische Testdaten ohne echte Kontodaten.')
            (source/'b.pdf').write_bytes((source/'a.pdf').read_bytes())
            make_pdf(source/'z.pdf','Synthetisches Schreiben ohne Bank und ohne Typ')
            make_pdf(source/'s.pdf','Weiteres synthetisches Schreiben bleibt unmarkiert')
            try:
                root = tk.Tk()
            except tk.TclError:
                self.skipTest('Keine grafische Anzeige verfügbar.')
            root.withdraw()
            try:
                gui = DocumentSorterWindow(root,DocumentSorter(PdfDocumentClassifier(),SqliteCopyJournal()),source)
                def complete():
                    deadline = time.monotonic()+15
                    while gui.busy and time.monotonic() < deadline:
                        root.update()
                        time.sleep(.01)
                    self.assertFalse(gui.busy)
                gui.scan()
                complete()
                self.assertEqual(len(gui.duplicates),1)
                duplicate = next(iter(gui.duplicates))
                self.assertEqual(gui.table.set(duplicate,'duplicate'),'Ja – weitere Quelle')
                gui.move_duplicates()
                complete()
                self.assertTrue((source/'a.pdf').exists())
                self.assertFalse((source/'b.pdf').exists())
                self.assertTrue((source/'dublikate'/'b.pdf').exists())
                clicked = next(key for key,document in gui.records.items() if document.source.name == 'z.pdf')
                other = next(key for key,document in gui.records.items() if document.source.name == 'a.pdf')
                outside = next(key for key,document in gui.records.items() if document.source.name == 's.pdf')
                gui.table.selection_set((other,clicked))
                with patch.object(gui.table,'identify_row',return_value=outside), patch.object(gui.context_menu,'tk_popup'):
                    gui.show_context_menu(NS(y=10,x_root=20,y_root=30))
                self.assertEqual(gui.table.selection(),(outside,),'Rechtsklick außerhalb der Auswahl wählt nur die angeklickte Zeile.')
                gui.table.selection_set((other,clicked))
                with patch.object(gui.table,'identify_row',return_value=clicked), patch.object(gui.context_menu,'tk_popup') as popup:
                    gui.show_context_menu(NS(y=10,x_root=20,y_root=30))
                    popup.assert_called_once_with(20,30)
                self.assertEqual(set(gui.table.selection()),{other,clicked},'Rechtsklick auf markierte Zeile erhält die Mehrfachauswahl.')
                self.assertEqual(gui.context_menu.entrycget(0,'label'),'Löschen')
                self.assertEqual(gui.context_menu.entrycget(1,'label'),'Zeile kopieren')
                before = (source/'z.pdf').read_bytes()
                expected = '\t'.join(str(value) for value in gui.table.item(clicked,'values'))
                gui.context_menu.invoke(1)
                self.assertEqual(root.clipboard_get(),expected)
                self.assertEqual((source/'z.pdf').read_bytes(),before)
                self.assertFalse((source/'gelöscht').exists(),'Zeile kopieren darf die PDF-Datei nicht verschieben.')
                gui.delete_context_source()
                complete()
                self.assertFalse((source/'z.pdf').exists())
                self.assertTrue((source/'gelöscht'/'z.pdf').exists())
                self.assertFalse((source/'a.pdf').exists())
                self.assertTrue((source/'gelöscht'/'a.pdf').exists())
                self.assertTrue((source/'s.pdf').exists(),'Nicht markierte Quelldateien bleiben erhalten.')
                self.assertTrue((source/'dublikate'/'b.pdf').exists(),'Nicht markierte vorher verschobene Dateien bleiben erhalten.')
                gui.scan()
                complete()
                self.assertEqual([document.source.name for document in gui.records.values()],['s.pdf'])
                self.assertEqual(len(list(source.rglob('*.pdf'))),4)
            finally:
                root.destroy()


if __name__ == "__main__":
    unittest.main()
