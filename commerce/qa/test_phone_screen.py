"""Synthetic uiautomator dumps: system UI is never returned and matching never guesses."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import phone_screen

FIXTURE = Path(__file__).with_name('fixtures') / 'phone_screen_synthetic.xml'


class PhoneScreen(unittest.TestCase):
    def setUp(self):
        self.raw = FIXTURE.read_text(encoding='utf-8')

    def parsed(self, raw=None):
        return phone_screen.parse_nodes(raw if raw is not None else self.raw, 1080, 2400)

    def test_status_bar_and_indicator_never_reach_the_caller(self):
        result = self.parsed()
        labels = [n['text'] or n['description'] for n in result['nodes']]
        self.assertNotIn('受控中 · Phone-Lab', labels)
        self.assertNotIn('控制提示', labels)
        self.assertTrue(all(n['package'] not in phone_screen.EXCLUDED_PACKAGES for n in result['nodes']))
        self.assertEqual(result['system_ui_excluded'], 3)

    def test_application_nodes_keep_order_bounds_and_centres(self):
        nodes = self.parsed()['nodes']
        self.assertEqual([n['text'] or n['description'] for n in nodes],
                         ['搜索', 'Поиск товаров', '加入购物车', '加入购物车', '已售罄', '返回'])
        search = nodes[0]
        self.assertEqual((search['bounds'], search['center'], search['resource_id']),
                         ([40, 120, 240, 200], [140, 160], 'com.example.shop:id/search'))
        self.assertFalse(nodes[4]['enabled'])
        self.assertEqual([n['index'] for n in nodes], list(range(len(nodes))))

    def test_unlabelled_and_offscreen_nodes_are_dropped(self):
        labels = [n['text'] for n in self.parsed()['nodes']]
        self.assertNotIn('屏幕外', labels)
        unclipped = phone_screen.parse_nodes(self.raw)
        self.assertIn('屏幕外', [n['text'] for n in unclipped['nodes']])

    def test_find_requires_one_unambiguous_enabled_target(self):
        nodes = self.parsed()['nodes']
        self.assertEqual(phone_screen.find(nodes, '搜索')['center'], [140, 160])
        self.assertEqual(phone_screen.find(nodes, 'поиск')['text'], 'Поиск товаров', 'case-insensitive, Cyrillic kept')
        with self.assertRaisesRegex(ValueError, '^phone_text_ambiguous$'):
            phone_screen.find(nodes, '加入购物车')
        self.assertEqual(phone_screen.find(nodes, '加入购物车', index=1)['center'], [290, 950])
        with self.assertRaisesRegex(ValueError, '^phone_text_not_found$'):
            phone_screen.find(nodes, '加入购物车', index=2)
        with self.assertRaisesRegex(ValueError, '^phone_text_not_found$'):
            phone_screen.find(nodes, '已售罄')
        with self.assertRaisesRegex(ValueError, '^phone_text_not_found$'):
            phone_screen.find(nodes, '受控中')
        self.assertEqual(phone_screen.find(nodes, '返回', exact=True)['description'], '返回')
        with self.assertRaisesRegex(ValueError, '^phone_text_not_found$'):
            phone_screen.find(nodes, '返', exact=True)
        for bad in (('', False, None), ('x' * 201, False, None), ('ok', 'yes', None), ('ok', False, -1), ('ok', False, True)):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, '^phone_text_target_invalid$'):
                phone_screen.find(nodes, *bad)

    def test_candidates_list_choices_after_ambiguity(self):
        rows = phone_screen.candidates(self.parsed()['nodes'], '加入')
        self.assertEqual([r['center'] for r in rows], [[290, 650], [290, 950]])

    def test_malformed_hostile_and_oversized_dumps_are_rejected(self):
        for raw in ('', 'ERROR: could not get idle state.', '<hierarchy><node', None, 5):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                phone_screen.parse_nodes(raw)
        entity = "<?xml version='1.0'?><!DOCTYPE x [<!ENTITY a 'b'>]><hierarchy><node text='&a;' bounds='[0,0][1,1]'/></hierarchy>"
        with self.assertRaisesRegex(ValueError, '^phone_screen_unreadable$'):
            phone_screen.parse_nodes(entity)
        with self.assertRaisesRegex(ValueError, '^phone_screen_too_large$'):
            phone_screen.parse_nodes('<hierarchy>' + 'x' * phone_screen.MAX_XML + '</hierarchy>')

    def test_streamed_dump_with_surrounding_output_is_accepted(self):
        noisy = 'UI hierchary dumped to: /dev/tty\n' + self.raw + '\nextra trailing output'
        self.assertEqual(len(self.parsed(noisy)['nodes']), 6)
        self.assertEqual(len(phone_screen.parse_nodes(self.raw.encode('utf-8'), 1080, 2400)['nodes']), 6)

    def test_control_characters_are_removed_and_text_is_bounded(self):
        for marker in ('&#7;', '&#x1B;', '\x07'):
            with self.subTest(marker=repr(marker)):
                raw = self.raw.replace('搜索', '搜' + marker + '索' + 'x' * 300)
                node = self.parsed(raw)['nodes'][0]
                self.assertTrue(node['text'].startswith('搜索'))
                self.assertNotIn('\x07', node['text'])
                self.assertEqual(len(node['text']), phone_screen.MAX_TEXT)
        # Ordinary entities and line breaks inside labels are kept.
        kept = self.parsed(self.raw.replace('搜索', 'A &amp; B&#10;C'))['nodes'][0]
        self.assertEqual(kept['text'], 'A & B\nC')


if __name__ == '__main__':
    unittest.main()
