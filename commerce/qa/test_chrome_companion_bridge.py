"""Offline unit tests for Chrome Companion multi-site extractors and capture bridge.

Zero network calls; synthetic identifiers and synthetic DOM fixtures only.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'commerce'))
sys.path.insert(0, str(ROOT / 'commerce/chrome_companion'))

from chrome_companion_bridge import (
    CAPTURES_DIRNAME,
    MAX_CAPTURE_BYTES,
    READ_ONLY,
    SCHEMA,
    TOOL_SPECS,
    ChromeCompanionBridge,
    build_evidence_payload_from_capture,
    definitions,
)
from commerce_core import Core
import native_host
from research import digest

DOSSIER_SHA = digest('synthetic-dossier-v1')


def _recent_iso(minutes_ago=5):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def _make_capture(
    *,
    site='1688',
    url='https://detail.1688.com/offer/99000111222.html',
    title='Synthetic Storage Box',
    price_text='¥12.50 - ¥15.00',
    images=None,
    observed_at=None,
    case_id=None,
    metadata=None,
):
    payload = {
        'schema': 'phone-lab-companion-capture-v1',
        'site': site,
        'url': url,
        'title': title,
        'price_text': price_text,
        'images': ['https://example.com/item-1.jpg'] if images is None else images,
        'observed_at': _recent_iso(5) if observed_at is None else observed_at,
        'case_id': case_id,
    }
    if metadata is not None:
        payload['metadata'] = metadata
    return native_host.validate_capture(payload)


class ChromeCompanionBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.core = Core(self.root / 'commerce.sqlite')
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.core.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def _bridge(self, saver=None):
        return ChromeCompanionBridge(self.core, self.root, saver=saver)

    def test_native_host_validate_capture_backward_compat_metadata_and_forbidden_fields(self):
        # 1. Backward compatibility when metadata is omitted.
        legacy_raw = {
            'schema': 'phone-lab-companion-capture-v1',
            'site': '1688',
            'url': 'https://detail.1688.com/offer/123456.html?author=demo&th=1',
            'title': 'Synthetic Box',
            'price_text': '¥9.90',
            'images': ['https://example.com/p1.jpg', 'javascript:alert(1)', 'http://insecure.example/a.jpg'],
            'observed_at': _recent_iso(10),
            'case_id': 'case_syn_01',
        }
        legacy = native_host.validate_capture(legacy_raw)
        self.assertNotIn('metadata', legacy)
        self.assertEqual(legacy['images'], ['https://example.com/p1.jpg'])
        self.assertEqual(legacy['capture_sha256'], native_host.compute_capture_sha256(legacy))

        # 2. Bounded metadata sanitization (control bytes stripped, capped at 200 chars, uppercase market/currency).
        upgraded = native_host.validate_capture({
            **legacy_raw,
            'metadata': {
                'item_id': '99000111222',
                'market': 'cn',
                'currency': 'cny',
                'merchant': 'Synthetic\x00Factory\nCo',
                'moq_text': '2件起批' + ('x' * 250),
                'rating_text': '4.9 分',
                'fulfillment_hint': '48h dispatch',
                'analytics_source': 'MoLA',
                'analytics_summary': '30d est sales 1200',
            },
        })
        meta = upgraded['metadata']
        self.assertEqual(meta['market'], 'CN')
        self.assertEqual(meta['currency'], 'CNY')
        self.assertEqual(meta['merchant'], 'Synthetic Factory Co')
        self.assertEqual(len(meta['moq_text']), 200)
        self.assertNotEqual(upgraded['capture_sha256'], legacy['capture_sha256'])

        # 3. Zero cookies, tokens, auth headers, or bearer/sk- secrets accepted.
        for bad_top in (
            {'cookies': 'sid=1'},
            {'authorization': 'Bearer ' + 'synthetic-token-1234567890'},
            {'headers': {'X-Test': '1'}},
            {'token': 'synthetic-tok'},
        ):
            with self.assertRaisesRegex(ValueError, 'companion_forbidden_field'):
                native_host.validate_capture({**legacy_raw, **bad_top})

        for bad_meta in (
            {'cookie': 'a=b'},
            {'auth_token': 'abc'},
            {'authorization': 'Bearer abc'},
            {'merchant': 'Bearer ' + 'synthetic-secret-value-12345'},
            {'merchant': 'sk-' + 'synthetic12345678901234567890'},
        ):
            with self.assertRaisesRegex(ValueError, 'companion_forbidden_metadata'):
                native_host.validate_capture({**legacy_raw, 'metadata': bad_meta})

        with self.assertRaisesRegex(ValueError, 'companion_invalid_metadata'):
            native_host.validate_capture({**legacy_raw, 'metadata': {'unknown_key': 'val'}})
        with self.assertRaisesRegex(ValueError, 'companion_invalid_metadata'):
            native_host.validate_capture({**legacy_raw, 'metadata': ['not-a-dict']})
        with self.assertRaisesRegex(ValueError, 'companion_forbidden_url_param'):
            native_host.validate_capture({**legacy_raw, 'url': 'https://detail.1688.com/offer/1.html?session_id=abc'})
        with self.assertRaisesRegex(ValueError, 'companion_forbidden_url_param'):
            native_host.validate_capture({**legacy_raw, 'url': 'https://www.amazon.com/dp/B0SYNTH123#access_token=syntheticsecret123'})
        with self.assertRaisesRegex(ValueError, 'companion_forbidden_url_param'):
            native_host.validate_capture({**legacy_raw, 'url': 'https://detail.1688.com/offer/1.html?token='})
        with self.assertRaisesRegex(ValueError, 'companion_forbidden_url_param'):
            native_host.validate_capture({**legacy_raw, 'url': 'https://detail.1688.com/offer/' + 'sk-' + 'synthetic12345678901234567890'})
        with self.assertRaisesRegex(ValueError, 'companion_forbidden_field'):
            native_host.validate_capture({**legacy_raw, 'case_id': 'Bearer ' + 'synthetic-secret-value-12345'})
        with self.assertRaisesRegex(ValueError, 'companion_invalid_url'):
            native_host.validate_capture({**legacy_raw, 'url': 'https://user:pass' + '@' + 'detail.1688.com/offer/1.html'})
        # Image URLs with forbidden query/fragment params are stripped by validate_capture.
        img_cleaned = native_host.validate_capture({
            **legacy_raw,
            'images': [
                'https://example.com/safe.jpg',
                'https://example.com/bad1.jpg?token=synthetic123',
                'https://example.com/bad2.jpg#access_token=synthetic123',
            ],
        })
        self.assertEqual(img_cleaned['images'], ['https://example.com/safe.jpg'])

        # 4. Persisted capture file has 0600 permissions inside 0700 folder; symlink rejected.
        saved = native_host.persist_capture(upgraded, self.root)
        saved_path = self.root / CAPTURES_DIRNAME / saved['saved_name']
        self.assertEqual(stat.S_IMODE(saved_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.root / CAPTURES_DIRNAME).stat().st_mode), 0o700)

        sym_state = self.root / 'sym_state'
        sym_state.mkdir()
        outside = self.root / 'outside_dir'
        outside.mkdir()
        (sym_state / CAPTURES_DIRNAME).symlink_to(outside)
        with self.assertRaisesRegex(ValueError, 'companion_captures_symlink_rejected'):
            native_host.persist_capture(upgraded, sym_state)

    def test_manifest_and_content_js_multi_site_extractors(self):
        manifest_path = ROOT / 'commerce/chrome_companion/manifest.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        self.assertEqual(manifest['manifest_version'], 3)
        self.assertNotIn('<all_urls>', manifest.get('host_permissions', []))
        self.assertNotIn('cookies', manifest.get('permissions', []))
        hosts = set(manifest.get('host_permissions', []))
        for required_host in (
            'https://*.1688.com/*',
            'https://*.ozon.ru/*',
            'https://*.amazon.com/*',
            'https://*.amazon.de/*',
            'https://*.amazon.co.uk/*',
            'https://*.amazon.ae/*',
            'https://*.amazon.sa/*',
            'https://*.mercadolibre.com.mx/*',
            'https://*.mercadolivre.com.br/*',
            'https://*.mercadolibre.cl/*',
            'https://*.mercadolibre.com.co/*',
            'https://*.mercadolibre.com.ar/*',
            'https://*.mpstats.io/*',
            'https://*.sellersprite.com/*',
            'https://*.helium10.com/*',
            'https://*.mengla.net/*',
        ):
            self.assertIn(required_host, hosts)
        self.assertEqual(manifest['content_scripts'][0]['js'], ['content.js'])

        # Execute content.js in Node with lightweight synthetic DOM mocks for all 5 site groups.
        content_js_path = ROOT / 'commerce/chrome_companion/content.js'
        harness = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');

function runCase(c) {
  const mkNode = (spec) => ({
    textContent: spec.text || '',
    currentSrc: spec.src || '',
    src: spec.src || '',
    getAttribute: (k) => (spec.attrs && spec.attrs[k]) || null,
  });
  const doc = {
    title: c.docTitle || '',
    querySelector: (sel) => {
      for (const part of sel.split(',').map((s) => s.trim())) {
        if (c.selectors[part]) return mkNode(c.selectors[part]);
      }
      return null;
    },
    querySelectorAll: (sel) => {
      if (sel === 'img') return (c.images || []).map((src) => mkNode({ src }));
      const out = [];
      for (const part of sel.split(',').map((s) => s.trim())) {
        if (c.lists && c.lists[part]) out.push(...c.lists[part].map((t) => mkNode({ text: t })));
      }
      return out;
    },
  };
  const u = new URL(c.url);
  const ctx = {
    location: { hostname: u.hostname, href: u.href, pathname: u.pathname },
    document: doc,
    Date,
    Array,
    Object,
    String,
    RegExp,
  };
  return vm.runInNewContext(code, ctx);
}

const fixtures = [
  {
    url: 'https://detail.1688.com/offer/8811223344.html',
    selectors: {
      '.title-text': { text: 'Synthetic Wholesale Organizer' },
      '.price-box': { text: '¥11.80 - ¥14.20' },
      '.start-quantity': { text: '50件起批' },
      '.shop-company-name': { text: 'Synthetic Hardware Factory' },
    },
    images: ['https://example.com/1688-a.jpg', 'https://example.com/avatar-logo.png'],
  },
  {
    url: 'https://www.ozon.ru/product/synthetic-mug-123456789/',
    selectors: {
      '[data-widget="webProductHeading"] h1': { text: 'Synthetic Mug RU' },
      '[data-widget="webPrice"]': { text: '1 490 ₽' },
      '[data-widget="webSingleProductScore"]': { text: '4.8 · 312 отзывов' },
      '[data-widget="webCurrentSeller"] a': { text: 'Synthetic Ozon Seller' },
    },
    images: ['https://example.com/ozon-1.jpg'],
  },
  {
    url: 'https://www.amazon.ae/dp/B0SYNTH123',
    selectors: {
      '#productTitle': { text: 'Synthetic Travel Kettle' },
      '#corePrice_feature_div .a-price .a-offscreen': { text: 'AED 129.00' },
      '#sellerProfileTriggerId': { text: 'Synthetic Gulf Store' },
      '#acrPopover': { text: '4.6 out of 5 stars' },
      '#acrCustomerReviewText': { text: '84 ratings' },
      '#SalesRank': { text: '#42 in Kitchen' },
    },
    images: ['https://example.com/amz-1.jpg'],
  },
  {
    url: 'https://articulo.mercadolibre.com.mx/MLM-987654321-synthetic-lamp-_JM',
    selectors: {
      '.ui-pdp-title': { text: 'Synthetic Desk Lamp MX' },
      '.ui-pdp-price__second-line .andes-money-amount__currency-symbol': { text: '$' },
      '.ui-pdp-price__second-line .andes-money-amount__fraction': { text: '499' },
      '.ui-pdp-seller__link-trigger': { text: 'SYNTHETIC_MX_SHOP' },
      '.ui-pdp-subtitle': { text: 'Nuevo | +250 vendidos' },
      '.ui-seller-data-status__title': { text: 'MercadoLíder Platinum' },
      '.ui-pdp-icon--full': { text: 'Full' },
    },
    images: ['https://example.com/mlm-1.jpg'],
  },
  {
    url: 'https://mpstats.io/ozon/category/home',
    selectors: {
      'h1': { text: 'MPSTATS Home Category' },
    },
    lists: {
      'table tr': ['SKU-SYN-1 | Revenue 250000 RUB', 'SKU-SYN-2 | Revenue 180000 RUB'],
    },
    images: ['https://example.com/mpstats-chart.png'],
  },
  {
    url: 'https://articulo.mercadolibre.com.co/MCO-987654321-synthetic-item-_JM',
    selectors: {
      '.ui-pdp-title': { text: 'Synthetic Colombia Item' },
      '.ui-pdp-price__second-line .andes-money-amount__currency-symbol': { text: '$' },
      '.ui-pdp-price__second-line .andes-money-amount__fraction': { text: '129000' },
    },
    images: ['https://example.com/mco-1.jpg'],
  },
  {
    url: 'https://www.ozon.ru/product/987654321/',
    selectors: {
      '[data-widget="webProductHeading"] h1': { text: 'Synthetic Numeric Ozon Item' },
      '[data-widget="webPrice"]': { text: '990 ₽' },
    },
    images: ['https://example.com/ozon-num.jpg'],
  },
];

const results = fixtures.map(runCase);
console.log(JSON.stringify(results));
"""
        done = subprocess.run(
            ['node', '-e', harness, str(content_js_path)],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        extracted = json.loads(done.stdout)
        self.assertEqual([r['site'] for r in extracted], ['1688', 'ozon', 'amazon', 'mercado', 'analytics', 'mercado', 'ozon'])

        # Every extracted fixture must pass native_host.validate_capture cleanly.
        validated = [native_host.validate_capture(r) for r in extracted]
        self.assertEqual(validated[0]['metadata']['item_id'], '8811223344')
        self.assertEqual(validated[0]['metadata']['moq_text'], '50件起批')
        self.assertEqual(validated[0]['metadata']['merchant'], 'Synthetic Hardware Factory')
        self.assertEqual(validated[0]['images'], ['https://example.com/1688-a.jpg'])

        self.assertEqual(validated[1]['metadata']['item_id'], '123456789')
        self.assertEqual(validated[1]['metadata']['currency'], 'RUB')
        self.assertEqual(validated[1]['metadata']['merchant'], 'Synthetic Ozon Seller')

        self.assertEqual(validated[2]['metadata']['item_id'], 'B0SYNTH123')
        self.assertEqual(validated[2]['metadata']['market'], 'AE')
        self.assertEqual(validated[2]['metadata']['currency'], 'AED')
        self.assertIn('#42 in Kitchen', validated[2]['metadata']['rating_text'])

        self.assertEqual(validated[3]['metadata']['item_id'], 'MLM987654321')
        self.assertEqual(validated[3]['metadata']['market'], 'MX')
        self.assertEqual(validated[3]['metadata']['currency'], 'MXN')
        self.assertEqual(validated[3]['metadata']['sold_text'], 'Nuevo | +250 vendidos')
        self.assertEqual(validated[3]['metadata']['fulfillment_hint'], 'Mercado Envíos Full')

        self.assertEqual(validated[4]['metadata']['analytics_source'], 'MPSTATS')
        self.assertIn('SKU-SYN-1', validated[4]['metadata']['analytics_summary'])

        # Colombia MCO item ID and direct numeric Ozon URL extraction.
        self.assertEqual(validated[5]['metadata']['item_id'], 'MCO987654321')
        self.assertEqual(validated[5]['metadata']['market'], 'CO')
        self.assertEqual(validated[5]['metadata']['currency'], 'COP')
        self.assertEqual(validated[6]['metadata']['item_id'], '987654321')

    def test_symlink_oversized_corrupt_tampered_sha_and_no_host_path_leaks(self):
        bridge = self._bridge()
        valid = _make_capture(site='ozon', url='https://www.ozon.ru/product/syn-101/', title='Valid Ozon Item')
        native_host.persist_capture(valid, self.root)

        folder = self.root / CAPTURES_DIRNAME
        # 1. Symlink capture file
        outside_json = self.root / 'outside_capture.json'
        outside_json.write_text(json.dumps(valid), encoding='utf-8')
        sym_sha = '1' * 64
        (folder / (sym_sha[:24] + '.json')).symlink_to(outside_json)

        # 2. Tampered capture file (modified price_text without updating capture_sha256)
        tampered = dict(valid, price_text='1 RUB TAMPERED')
        tampered_sha = '2' * 64
        (folder / (tampered_sha[:24] + '.json')).write_text(json.dumps(tampered), encoding='utf-8')

        # 3. Corrupt JSON file
        corrupt_sha = '3' * 64
        (folder / (corrupt_sha[:24] + '.json')).write_text('{broken json', encoding='utf-8')

        # 4. Oversized file (>512 KiB)
        big_sha = '4' * 64
        (folder / (big_sha[:24] + '.json')).write_bytes(b' ' * (MAX_CAPTURE_BYTES + 16))

        # 5. Local files bypassing native_host with secret token in image query, URL fragment, or case_id
        #    (even with matching recomputed capture_sha256!) must be rejected fail-closed.
        def write_raw_signed(body):
            signed = dict(body)
            signed['capture_sha256'] = native_host.compute_capture_sha256(signed)
            (folder / (signed['capture_sha256'][:24] + '.json')).write_text(json.dumps(signed), encoding='utf-8')
            return signed['capture_sha256']

        base_body = {k: v for k, v in valid.items() if k != 'capture_sha256'}
        img_tok_sha = write_raw_signed({**base_body, 'images': ['https://example.com/a.jpg?token=synthetic123']})
        frag_tok_sha = write_raw_signed({**base_body, 'url': 'https://www.ozon.ru/product/syn-101/#access_token=synthetic123'})
        case_tok_sha = write_raw_signed({**base_body, 'case_id': 'Bearer ' + 'synthetic-secret-value-12345'})

        # list_captures skips invalid files cleanly, exposes only valid capture, and leaks ZERO host paths.
        listed = bridge.list_captures()
        self.assertEqual(listed['total'], 1)
        self.assertEqual(listed['captures'][0]['capture_sha256'], valid['capture_sha256'])
        self.assertEqual(listed['skipped_invalid_count'], 7)
        self.assertEqual(listed['skipped_reasons'].get('companion_capture_symlink_rejected'), 1)
        self.assertEqual(listed['skipped_reasons'].get('companion_capture_integrity_mismatch'), 1)
        self.assertEqual(listed['skipped_reasons'].get('companion_capture_corrupt'), 1)
        self.assertEqual(listed['skipped_reasons'].get('companion_capture_too_large'), 1)
        self.assertEqual(listed['skipped_reasons'].get('companion_capture_forbidden_field'), 3)

        dumped_list = json.dumps(listed, ensure_ascii=False)
        self.assertNotIn(str(self.root), dumped_list)
        self.assertNotIn(CAPTURES_DIRNAME, dumped_list)

        detail = bridge.get_capture(valid['capture_sha256'])
        self.assertTrue(detail['integrity_verified'])
        dumped_detail = json.dumps(detail, ensure_ascii=False)
        self.assertNotIn(str(self.root), dumped_detail)
        self.assertNotIn(CAPTURES_DIRNAME, dumped_detail)

        # Direct get_capture raises explicit fail-closed errors on bad files and path traversal.
        with self.assertRaisesRegex(ValueError, 'companion_capture_symlink_rejected'):
            bridge.get_capture(sym_sha)
        with self.assertRaisesRegex(ValueError, 'companion_capture_integrity_mismatch'):
            bridge.get_capture(tampered_sha)
        with self.assertRaisesRegex(ValueError, 'companion_capture_corrupt'):
            bridge.get_capture(corrupt_sha)
        with self.assertRaisesRegex(ValueError, 'companion_capture_too_large'):
            bridge.get_capture(big_sha)
        for bad_sha in (img_tok_sha, frag_tok_sha, case_tok_sha):
            with self.assertRaisesRegex(ValueError, 'companion_capture_forbidden_field'):
                bridge.get_capture(bad_sha)
        for traversal in ('../auth.token', '../../etc/passwd', 'not-a-sha', 'a' * 63):
            with self.assertRaisesRegex(ValueError, 'companion_invalid_capture_sha256'):
                bridge.get_capture(traversal)
        with self.assertRaisesRegex(ValueError, 'companion_capture_invalid_schema'):
            build_evidence_payload_from_capture(None)

        # Symlink captures directory itself is rejected.
        sym_root = self.root / 'sym_root'
        sym_root.mkdir()
        (sym_root / CAPTURES_DIRNAME).symlink_to(folder)
        sym_bridge = ChromeCompanionBridge(self.core, sym_root)
        with self.assertRaisesRegex(ValueError, 'companion_captures_symlink_rejected'):
            sym_bridge.list_captures()

    def test_multi_site_evidence_payload_mapping_and_product_evidence_compatibility(self):
        bridge = self._bridge()
        cases = [
            (
                _make_capture(
                    site='1688',
                    url='https://detail.1688.com/offer/55001122.html',
                    title='Synthetic 1688 Supplier',
                    price_text='¥10.00',
                    observed_at=_recent_iso(30),
                    metadata={'item_id': '55001122', 'merchant': 'Synthetic Factory A', 'moq_text': '10 pcs', 'currency': 'CNY', 'market': 'CN'},
                ),
                'supplier',
                '1688',
                'CN',
                {},
                'original',
            ),
            (
                _make_capture(
                    site='ozon',
                    url='https://www.ozon.ru/product/synthetic-item-778899/',
                    title='Synthetic Ozon Competitor',
                    price_text='1590 RUB',
                    observed_at=_recent_iso(25),
                    metadata={'item_id': '778899', 'merchant': 'Ozon Shop B', 'currency': 'RUB', 'market': 'RU'},
                ),
                'competitor',
                'ozon',
                'RU',
                {'currency': 'RUB'},
                'original',
            ),
            (
                _make_capture(
                    site='amazon',
                    url='https://www.amazon.de/dp/B0SYNTH999',
                    title='Synthetic Amazon DE',
                    price_text='€24.99',
                    observed_at=_recent_iso(20),
                    metadata={'item_id': 'B0SYNTH999', 'merchant': 'DE Seller C', 'currency': 'EUR', 'market': 'DE'},
                ),
                'competitor',
                'amazon',
                'DE',
                {'currency': 'EUR'},
                'original',
            ),
            (
                _make_capture(
                    site='amazon',
                    url='https://www.amazon.ae/dp/B0SYNTH888',
                    title='Synthetic Amazon AE',
                    price_text='AED 99',
                    observed_at=_recent_iso(18),
                    metadata={'item_id': 'B0SYNTH888', 'merchant': 'AE Seller D', 'currency': 'AED', 'market': 'AE'},
                ),
                'competitor',
                'other',
                'AE',
                {'currency': 'AED'},
                'original',
            ),
            (
                _make_capture(
                    site='mercado',
                    url='https://articulo.mercadolibre.com.mx/MLM123456789',
                    title='Synthetic ML MX',
                    price_text='$399 MXN',
                    observed_at=_recent_iso(15),
                    metadata={'item_id': 'MLM123456789', 'merchant': 'MX Seller E', 'currency': 'MXN', 'market': 'MX', 'sold_text': '+100 vendidos'},
                ),
                'competitor',
                'mercado',
                'MX',
                {'currency': 'MXN'},
                'original',
            ),
            (
                _make_capture(
                    site='analytics',
                    url='https://mpstats.io/ozon/category/demo',
                    title='Synthetic MPSTATS Report',
                    price_text='',
                    observed_at=_recent_iso(10),
                    metadata={'analytics_source': 'MPSTATS', 'analytics_summary': 'Avg 1800 RUB'},
                ),
                'market',
                'other',
                'GLOBAL',
                {},
                'document',
            ),
        ]

        # Validate every generated payload against real ProductEvidence.validate_source
        # AND verify live end-to-end import_to_evidence -> ProductEvidence.source_save!
        import test_organization as org_fixtures
        org_fix = org_fixtures.OrganizationTests()
        org_fix.setUp()
        self.addCleanup(org_fix.tearDown)
        app, case_id = org_fix.app, org_fix.cid

        for idx, (cap, exp_kind, exp_platform, exp_market, exp_metrics, exp_role) in enumerate(cases):
            native_host.persist_capture(cap, self.root)
            payload = bridge.build_evidence_payload(cap['capture_sha256'])
            self.assertEqual(payload['kind'], exp_kind)
            self.assertEqual(payload['platform'], exp_platform)
            self.assertEqual(payload['market'], exp_market)
            self.assertEqual(payload['metrics'], exp_metrics)
            self.assertEqual(payload['review_state'], 'unreviewed')
            self.assertIn(cap['capture_sha256'], payload['notes'])
            self.assertEqual(payload['images'][0]['role'], exp_role)
            # Real ProductEvidence validator and source_save accept it end-to-end!
            validated = app.product_evidence.validate_source(case_id, payload)
            self.assertEqual(validated['review_state'], 'unreviewed')
            dossier_sha = app.product_evidence.get(case_id)['dossier_sha256']
            receipt = bridge.import_to_evidence(
                cap['capture_sha256'],
                case_id,
                expected_dossier_sha256=dossier_sha,
                actor='synthetic-owner',
                idempotency_key=f'real-pe-{idx}',
                saver=app.product_evidence.source_save,
            )
            self.assertTrue(receipt['ok'])
            self.assertTrue(receipt['entry_id'].startswith('ev_'))

        # Unsafe http:// URL fails closed on evidence mapping.
        http_cap = _make_capture(site='1688', url='http://detail.1688.com/offer/1.html')
        with self.assertRaisesRegex(ValueError, 'companion_evidence_url_unsafe'):
            build_evidence_payload_from_capture(http_cap)

    def test_idempotent_import_conflict_rejection_filtering_and_concurrency(self):
        saved_calls = []

        def fake_saver(*, case_id, entry_id, payload, expected_revision, expected_dossier_sha256, idempotency_key, actor):
            saved_calls.append({
                'case_id': case_id,
                'entry_id': entry_id,
                'expected_revision': expected_revision,
                'expected_dossier_sha256': expected_dossier_sha256,
                'idempotency_key': idempotency_key,
                'actor': actor,
                'kind': payload['kind'],
            })
            eid = 'ev_' + digest(f'{case_id}:{idempotency_key}')[:32]
            return {
                'entry': {'id': eid, 'revision': 1, 'sha256': digest(f'entry:{eid}')},
                'reused': False,
                'external_execution_allowed': False,
            }

        bridge = self._bridge(saver=fake_saver)
        c1 = _make_capture(
            site='1688',
            url='https://detail.1688.com/offer/10001.html',
            title='Older Capture',
            observed_at=_recent_iso(60),
            metadata={'item_id': '10001', 'merchant': 'Factory One'},
        )
        c2 = _make_capture(
            site='ozon',
            url='https://www.ozon.ru/product/newer-20002/',
            title='Newer Capture',
            observed_at=_recent_iso(10),
            metadata={'item_id': '20002', 'merchant': 'Ozon Shop Two', 'currency': 'RUB'},
        )
        native_host.persist_capture(c1, self.root)
        native_host.persist_capture(c2, self.root)

        # Sorted newest-first before any imports.
        all_before = bridge.list_captures()
        self.assertEqual([x['capture_sha256'] for x in all_before['captures']], [c2['capture_sha256'], c1['capture_sha256']])
        self.assertEqual(bridge.list_captures(site='1688')['total'], 1)
        self.assertEqual(bridge.list_captures(imported=True)['total'], 0)
        self.assertEqual(bridge.list_captures(imported=False)['total'], 2)

        # First import succeeds and calls saver once.
        r1 = bridge.import_to_evidence(
            c1['capture_sha256'],
            'case_syn_A',
            expected_dossier_sha256=DOSSIER_SHA,
            actor='owner-1',
            idempotency_key='idem-imp-1',
        )
        self.assertTrue(r1['ok'])
        self.assertFalse(r1['reused'])
        self.assertFalse(r1['already_imported'])
        self.assertFalse(r1['external_execution_allowed'])
        self.assertEqual(len(saved_calls), 1)
        self.assertEqual(saved_calls[0]['entry_id'], '')
        self.assertEqual(saved_calls[0]['expected_revision'], 0)

        # Filter by imported reflects durable SQLite receipt.
        self.assertEqual(bridge.list_captures(imported=True)['total'], 1)
        self.assertEqual(bridge.list_captures(imported=False)['total'], 1)
        self.assertTrue(bridge.get_capture(c1['capture_sha256'])['imported'])

        # Duplicate call with same idempotency_key returns existing receipt without calling saver again.
        r1_dup = bridge.import_to_evidence(
            c1['capture_sha256'],
            'case_syn_A',
            expected_dossier_sha256=DOSSIER_SHA,
            actor='owner-1',
            idempotency_key='idem-imp-1',
        )
        self.assertTrue(r1_dup['reused'])
        self.assertTrue(r1_dup['already_imported'])
        self.assertEqual(r1_dup['entry_id'], r1['entry_id'])
        self.assertEqual(len(saved_calls), 1)

        # Reusing same idempotency_key for a different capture raises conflict.
        with self.assertRaisesRegex(ValueError, 'companion_import_idempotency_conflict'):
            bridge.import_to_evidence(
                c2['capture_sha256'],
                'case_syn_A',
                expected_dossier_sha256=DOSSIER_SHA,
                actor='owner-1',
                idempotency_key='idem-imp-1',
            )
        self.assertEqual(len(saved_calls), 1)

        # Same (capture_sha256, case_id) with a new idempotency_key never double-imports.
        r1_same_pair = bridge.import_to_evidence(
            c1['capture_sha256'],
            'case_syn_A',
            expected_dossier_sha256=DOSSIER_SHA,
            actor='owner-1',
            idempotency_key='idem-imp-2',
        )
        self.assertTrue(r1_same_pair['reused'])
        self.assertEqual(r1_same_pair['entry_id'], r1['entry_id'])
        self.assertEqual(len(saved_calls), 1)

        # Same (capture_sha256, case_id) with conflicting kind/market raises conflict.
        with self.assertRaisesRegex(ValueError, 'companion_capture_already_imported_conflict'):
            bridge.import_to_evidence(
                c1['capture_sha256'],
                'case_syn_A',
                expected_dossier_sha256=DOSSIER_SHA,
                actor='owner-1',
                idempotency_key='idem-imp-3',
                kind='market',
                market='RU',
            )
        self.assertEqual(len(saved_calls), 1)

        # Importing same capture into a different case_id succeeds independently.
        r1_other_case = bridge.import_to_evidence(
            c1['capture_sha256'],
            'case_syn_B',
            expected_dossier_sha256=DOSSIER_SHA,
            actor='owner-1',
            idempotency_key='idem-imp-b1',
        )
        self.assertFalse(r1_other_case['reused'])
        self.assertEqual(len(saved_calls), 2)

        # Concurrent imports of c2 into case_syn_A call saver exactly once.
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(
                pool.map(
                    lambda idx: bridge.import_to_evidence(
                        c2['capture_sha256'],
                        'case_syn_A',
                        expected_dossier_sha256=DOSSIER_SHA,
                        actor='owner-1',
                        idempotency_key=f'idem-conc-{idx}',
                    ),
                    range(6),
                )
            )
        self.assertEqual(sum(1 for r in results if not r['reused']), 1)
        self.assertEqual(sum(1 for r in results if r['reused']), 5)
        self.assertEqual(len(saved_calls), 3)

        # Missing saver fails cleanly without writing a DB row.
        no_saver_bridge = self._bridge(saver=None)
        with self.assertRaisesRegex(ValueError, 'companion_evidence_saver_unavailable'):
            no_saver_bridge.import_to_evidence(
                c2['capture_sha256'],
                'case_syn_C',
                expected_dossier_sha256=DOSSIER_SHA,
                actor='owner-1',
                idempotency_key='idem-nosaver',
            )

    def test_mcp_tool_specs_and_invoke_routing(self):
        names = {spec['name'] for spec in TOOL_SPECS}
        self.assertEqual(names, {
            'commerce_companion_captures_list',
            'commerce_companion_capture_get',
            'commerce_companion_capture_import',
        })
        self.assertEqual(READ_ONLY, {
            'commerce_companion_captures_list',
            'commerce_companion_capture_get',
        })

        def fake_schema(props=None, req=None):
            return {'type': 'object', 'properties': props or {}, 'required': req or [], 'additionalProperties': False}

        defs = definitions(fake_schema, {'type': 'string'})
        self.assertEqual({d[0] for d in defs}, names)

        cap = _make_capture(site='ozon', url='https://www.ozon.ru/product/mcp-1/', metadata={'merchant': 'Shop M'})
        native_host.persist_capture(cap, self.root)

        calls = []
        bridge = self._bridge(saver=lambda **kw: (calls.append(kw), {'entry': {'id': 'ev_' + 'a' * 32, 'revision': 1, 'sha256': 'b' * 64}})[1])

        listed = bridge.invoke('commerce_companion_captures_list', {'site': 'ozon', 'limit': 10})
        self.assertEqual(listed['schema'], SCHEMA)
        self.assertEqual(listed['total'], 1)

        got = bridge.invoke('commerce_companion_capture_get', {'capture_sha256': cap['capture_sha256']})
        self.assertEqual(got['capture']['capture_sha256'], cap['capture_sha256'])
        self.assertEqual(calls, [])

        # Import via MCP without explicit actor defaults cleanly to companion-bridge.
        imported = bridge.invoke('commerce_companion_capture_import', {
            'capture_sha256': cap['capture_sha256'],
            'case_id': 'case_mcp_1',
            'expected_dossier_sha256': DOSSIER_SHA,
            'idempotency_key': 'idem-mcp-1',
        })
        self.assertTrue(imported['ok'])
        self.assertEqual(imported['actor'], 'companion-bridge')
        self.assertEqual(len(calls), 1)

        with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
            bridge.invoke('commerce_companion_capture_get', {'capture_sha256': cap['capture_sha256'], 'extra': 1})
        with self.assertRaisesRegex(ValueError, 'unknown_tool'):
            bridge.invoke('commerce_companion_unknown', {})

    def test_service_invoke_companion_capture_import_to_real_product_evidence(self):
        import mcp_disclosure
        import mcp_server
        import test_organization as org_fixtures
        from service import TOOLS

        expected = (
            'commerce_companion_captures_list',
            'commerce_companion_capture_get',
            'commerce_companion_capture_import',
        )
        tool_names = {name for name, _, _ in TOOLS}
        for name in expected:
            self.assertIn(name, tool_names)
        self.assertTrue(mcp_server._tool_annotations('commerce_companion_captures_list')['readOnlyHint'])
        self.assertFalse(mcp_server._tool_annotations('commerce_companion_captures_list')['openWorldHint'])
        self.assertTrue(mcp_server._tool_annotations('commerce_companion_capture_get')['readOnlyHint'])
        self.assertFalse(mcp_server._tool_annotations('commerce_companion_capture_get')['openWorldHint'])
        self.assertFalse(mcp_server._tool_annotations('commerce_companion_capture_import')['readOnlyHint'])
        self.assertFalse(mcp_server._tool_annotations('commerce_companion_capture_import')['destructiveHint'])
        self.assertFalse(mcp_server._tool_annotations('commerce_companion_capture_import')['openWorldHint'])

        sourcing_names = {row[0] for row in mcp_disclosure.select_tools(TOOLS, 'toolset', 'sourcing')}
        for name in expected:
            self.assertIn(name, sourcing_names)

        org_fix = org_fixtures.OrganizationTests()
        org_fix.setUp()
        self.addCleanup(org_fix.tearDown)
        app, case_id = org_fix.app, org_fix.cid

        cap = _make_capture(
            site='1688',
            url='https://detail.1688.com/offer/99887766.html',
            title='Synthetic Service Wired 1688 Offer',
            price_text='¥18.50',
            observed_at=_recent_iso(5),
            metadata={'item_id': '99887766', 'merchant': 'Synthetic Factory Z', 'currency': 'CNY', 'market': 'CN', 'moq_text': '2件起批'},
        )
        native_host.persist_capture(cap, app.state)

        listed = app.invoke('commerce_companion_captures_list', {'site': '1688', 'imported': False}, 'test')
        self.assertEqual(listed['total'], 1)
        self.assertEqual(listed['captures'][0]['capture_sha256'], cap['capture_sha256'])

        detail = app.invoke('commerce_companion_capture_get', {'capture_sha256': cap['capture_sha256']}, 'test')
        self.assertFalse(detail['imported'])
        self.assertEqual(detail['evidence_preview']['kind'], 'supplier')

        dossier = app.invoke('commerce_product_evidence_get', {'case_id': case_id}, 'test')
        imported = app.invoke(
            'commerce_companion_capture_import',
            {
                'capture_sha256': cap['capture_sha256'],
                'case_id': case_id,
                'expected_dossier_sha256': dossier['dossier_sha256'],
                'idempotency_key': 'svc-companion-import-1',
                'actor': 'synthetic-owner',
            },
            'test',
        )
        self.assertTrue(imported['ok'])
        self.assertFalse(imported['reused'])
        self.assertTrue(imported['entry_id'].startswith('ev_'))
        self.assertFalse(imported['external_execution_allowed'])

        # Confirm genuine ProductEvidence source persisted with unreviewed state and capture SHA provenance.
        after_dossier = app.invoke('commerce_product_evidence_get', {'case_id': case_id}, 'test')
        created = next(item for item in after_dossier['sources'] if item['id'] == imported['entry_id'])
        self.assertEqual(created['kind'], 'supplier')
        self.assertEqual(created['review_state'], 'unreviewed')
        self.assertIn(cap['capture_sha256'], created['notes'])

        # Duplicate invoke with same key is strictly idempotent (no second entry created).
        replay = app.invoke(
            'commerce_companion_capture_import',
            {
                'capture_sha256': cap['capture_sha256'],
                'case_id': case_id,
                'expected_dossier_sha256': dossier['dossier_sha256'],
                'idempotency_key': 'svc-companion-import-1',
                'actor': 'synthetic-owner',
            },
            'test',
        )
        self.assertTrue(replay['reused'])
        self.assertEqual(replay['entry_id'], imported['entry_id'])
        self.assertEqual(len(app.invoke('commerce_product_evidence_get', {'case_id': case_id}, 'test')['sources']), len(after_dossier['sources']))


if __name__ == '__main__':
    unittest.main()
