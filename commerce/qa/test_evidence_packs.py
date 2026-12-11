"""Evidence pack encoding: exact length, hash binding and rejection of tampering."""
import hashlib
import lzma
import sys
from pathlib import Path
import unittest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import evidence_packs


class EvidencePackTests(unittest.TestCase):
    def test_unpack_returns_the_exact_declared_length(self):
        raw = b'synthetic-archive-bytes' * 64
        packed = lzma.compress(raw)
        self.assertEqual(evidence_packs.unpack(packed, len(raw)), raw)

    def test_unpack_rejects_wrong_lengths_trailing_data_and_oversize(self):
        raw = b'x' * 1000
        packed = lzma.compress(raw)
        for data, length, code in ((packed, len(raw) - 1, 'evidence_pack_invalid'),
                                   (packed, 0, 'evidence_pack_invalid'),
                                   (packed, evidence_packs.BATCH_BYTES + 1, 'evidence_pack_invalid'),
                                   (packed + b'extra', len(raw), 'evidence_pack_invalid'),
                                   (b'not-lzma', 10, 'evidence_pack_invalid')):
            with self.subTest(length=length), self.assertRaisesRegex(ValueError, code):
                evidence_packs.unpack(data, length)

    def test_member_is_bound_to_offset_size_and_hash(self):
        raw = b'header' + b'payload-bytes' + b'trailer'
        offset = len(b'header')
        value = b'payload-bytes'
        receipt = {'archive_bytes': len(value), 'archive_sha256': hashlib.sha256(value).hexdigest()}
        self.assertEqual(evidence_packs.member(raw, offset, receipt), value)
        for bad in ({**receipt, 'archive_sha256': 'a' * 64}, {**receipt, 'archive_bytes': len(value) + 1}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'evidence_ar'):
                evidence_packs.member(raw, offset, bad)
        with self.assertRaisesRegex(ValueError, 'evidence_ar'):
            evidence_packs.member(raw, -1, receipt)

    def test_consolidate_does_nothing_below_the_batch_size(self):
        class Capacity:
            class archives:
                @staticmethod
                def glob(_pattern):
                    return []

        self.assertEqual(evidence_packs.consolidate(Capacity()), 0)
        self.assertEqual(evidence_packs.BATCH_FILES, 96)
        self.assertEqual(evidence_packs.PACK_NAME, 'packed-archives.sqlite')


if __name__ == '__main__':
    unittest.main()
