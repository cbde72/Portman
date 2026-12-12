import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.document_sorter_settings import SorterSettings
from portman_v10.infrastructure.document_sorter_settings import JsonSorterSettingsStore


class SorterSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = JsonSorterSettingsStore(self.root/'konfiguration'/'einstellungen.json')
        self.default = SorterSettings(str(self.root/'history'),str(self.root/'history'))

    def test_missing_settings_keep_defaults_without_writing(self):
        self.assertEqual(self.store.load(self.default),self.default)
        self.assertFalse(self.store.path.parent.exists())

    def test_paths_and_recursive_flag_survive_new_store_instance(self):
        saved = SorterSettings(str(self.root/'Quelle mit Leerzeichen'),str(self.root/'Ziel Ä Ö Ü'),False)
        self.store.save(saved)
        self.assertEqual(JsonSorterSettingsStore(self.store.path).load(self.default),saved)
        self.assertFalse(Path(saved.target_base).exists(),'Einstellungen dürfen keine Dokumentablage erzeugen.')
        self.assertEqual(json.loads(self.store.path.read_text(encoding='utf-8'))['version'],1)

    def test_invalid_or_damaged_payloads_are_reported_without_rewriting(self):
        self.store.path.parent.mkdir(parents=True)
        for content in ('{defekt','[]','{"version":2}',json.dumps({'version':1,'source':'Test','target_base':'Ziel','recursive':'false'})):
            self.store.path.write_text(content,encoding='utf-8')
            with self.subTest(content=content), self.assertRaises(ValueError):
                self.store.load(self.default)
            self.assertEqual(self.store.path.read_text(encoding='utf-8'),content)

    def test_failed_replace_or_write_preserves_previous_settings(self):
        self.store.save(self.default)
        before = self.store.path.read_bytes()
        changed = SorterSettings('Neue Quelle','Neues Ziel',False)
        for operation in ('os.replace','os.fsync'):
            with self.subTest(operation=operation), patch('portman_v10.infrastructure.document_sorter_settings.'+operation,side_effect=OSError('synthetischer Schreibfehler')):
                with self.assertRaises(OSError):
                    self.store.save(changed)
            self.assertEqual(self.store.path.read_bytes(),before)
            self.assertEqual(list(self.store.path.parent.glob('*.tmp')),[])

    def test_invalid_settings_are_not_saved_over_existing_values(self):
        self.store.save(self.default)
        before = self.store.path.read_bytes()
        for settings in (SorterSettings('','Ziel'),SorterSettings('Quelle',' '),SorterSettings('Quelle','Ziel','false')):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                self.store.save(settings)
            self.assertEqual(self.store.path.read_bytes(),before)

    def test_default_storage_is_user_specific_and_independent_of_archive(self):
        with patch.dict(os.environ,{'LOCALAPPDATA':str(self.root),'XDG_CONFIG_HOME':str(self.root)}):
            store = JsonSorterSettingsStore()
        self.assertEqual(store.path,self.root/'Portman'/'DokumentSortierer'/'einstellungen.json')


if __name__ == '__main__':
    unittest.main()
