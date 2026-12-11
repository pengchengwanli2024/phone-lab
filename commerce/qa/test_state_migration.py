"""Portable live snapshot and isolated restore, with synthetic private material."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from state_migration import copy_entries, inventory, pack, restore


class Migration(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.state=root/'source'
        self.bundle=root/'package'
        self.target=root/'destination'
        self.state.mkdir()
        self.notes=root/'notes'
        self.notes.mkdir()
        (self.notes/'note.md').write_text('synthetic note')
        (self.state/'config.json').write_text(json.dumps({'knowledge_root':str(self.notes),'setting':True}))
        (self.state/'auth.token').write_text('synthetic-fixture')
        with closing(sqlite3.connect(self.state/'commerce.sqlite')) as db:
            db.execute('create table tasks(id text)')
            db.execute("insert into tasks values('previous')")
            db.commit()

    def test_roundtrip_rebases_only_knowledge_and_restores_private_files(self):
        media=self.state/'product-evidence-media';media.mkdir()
        (media/'fixture').write_bytes(b'original')
        (self.state/'server.lock').touch()
        gallery=self.state.parent/'original-productions'
        gallery.mkdir()
        (gallery/'original.png').write_bytes(b'full-resolution-source')
        sha=pack(self.state,self.bundle,[('gallery',gallery)])['manifest_sha256']
        restore(self.bundle,self.target,sha)
        self.assertEqual((self.target/'assets/gallery/original.png').read_bytes(),b'full-resolution-source')
        state=self.target/'state'
        cfg=json.loads((state/'config.json').read_text())
        self.assertTrue(cfg['setting'])
        self.assertEqual((Path(cfg['knowledge_root'])/'note.md').read_text(),'synthetic note')
        self.assertEqual((state/'product-evidence-media/fixture').read_bytes(),b'original')
        self.assertFalse((state/'server.lock').exists())
        self.assertEqual((state/'auth.token').read_text(),'synthetic-fixture')
        self.assertEqual((state/'auth.token').stat().st_mode & 0o777,0o600)
        with closing(sqlite3.connect(state/'commerce.sqlite')) as db:
            self.assertEqual(db.execute('select id from tasks').fetchone(),('previous',))
        with self.assertRaisesRegex(ValueError,'already_exists'):restore(self.bundle,self.target,sha)

    def test_installed_skills_copy_only_registered_content_and_require_matching_hash(self):
        import hashlib
        from install_app import install_skill_sources
        stage = self.state.parent/'app'
        index = stage/'commerce/sealeap/catalogue.json'
        index.parent.mkdir(parents=True)
        sources = self.state.parent/'references'
        repo = sources/'example'
        (repo/'skill').mkdir(parents=True)
        (repo/'LICENSE').write_text('example license')
        (repo/'private.log').write_text('excluded')
        reference = repo/'skill/SKILL.md'
        reference.write_bytes(b'sample')
        index.write_text(json.dumps({'skills': [{'repo':'example','path':'skill/SKILL.md',
            'files':[{'path':'SKILL.md','sha256': hashlib.sha256(b'sample').hexdigest()}]}],
            'sources':[{'id':'example'}]}))
        self.assertEqual(install_skill_sources(stage, sources), 1)
        installed = stage/'.local/sealeap-sources/example'
        self.assertEqual((installed/'skill/SKILL.md').read_bytes(), b'sample')
        self.assertTrue((installed/'LICENSE').is_file())
        self.assertFalse((installed/'private.log').exists())
        reference.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'integrity'):
            install_skill_sources(stage, sources)

    def test_rejects_tampering_without_publishing_partial_destination(self):
        sha=pack(self.state,self.bundle)['manifest_sha256']
        with self.assertRaisesRegex(ValueError,'digest_mismatch'):restore(self.bundle,self.target,'wrong')
        (self.bundle/'data/state/auth.token').write_text('changed')
        with self.assertRaisesRegex(ValueError,'content_mismatch'):restore(self.bundle,self.target,sha)
        self.assertFalse(self.target.exists())

    def test_pack_uses_knowledge_root_from_the_captured_configuration(self):
        updated = self.state.parent/'new-notes'
        updated.mkdir()
        (updated/'new.md').write_text('new source version')
        config = self.state/'config.json'
        replacement = {'knowledge_root': str(updated), 'setting': 'new configuration'}
        captured = False

        def change_before_inventory(root, *args, **kwargs):
            nonlocal captured
            if root == self.state.resolve() and kwargs.get('state') and not captured:
                captured = True
                config.write_text(json.dumps(replacement))
            return inventory(root, *args, **kwargs)

        with patch('state_migration.inventory', side_effect=change_before_inventory):
            sha = pack(self.state, self.bundle)['manifest_sha256']
        restore(self.bundle, self.target, sha)
        saved = json.loads((self.target/'state/config.json').read_text())
        self.assertEqual(saved['setting'], 'new configuration')
        notes = Path(saved['knowledge_root'])
        self.assertEqual(sorted(path.name for path in notes.iterdir()), ['new.md'])
        self.assertEqual((notes/'new.md').read_text(), 'new source version')

    def test_rejects_configuration_changed_after_its_copy(self):
        updated = self.state.parent/'new-notes'
        updated.mkdir()

        def change_after_copy(source, destination, entries):
            copy_entries(source, destination, entries)
            if source == self.state.resolve():
                (source/'config.json').write_text(json.dumps({'knowledge_root': str(updated), 'setting': 'changed'}))

        with patch('state_migration.copy_entries', side_effect=change_after_copy):
            with self.assertRaisesRegex(ValueError, 'files_changed_during_snapshot'):
                pack(self.state, self.bundle)
        self.assertFalse(self.bundle.exists())

    def test_rejects_recursion_and_links(self):
        with self.assertRaisesRegex(ValueError,'overlap'):pack(self.state,self.notes/'nested')
        (self.notes/'linked').symlink_to(self.state/'auth.token')
        with self.assertRaisesRegex(ValueError,'unsupported_link'):pack(self.state,self.bundle)
        self.assertFalse(self.bundle.exists())
