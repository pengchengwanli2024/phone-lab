"""Offline unit tests for commerce/platform_oauth.py and marketplace_adapters token_provider hook.

Zero network calls; synthetic secrets/tokens and deterministic clock only.
"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import stat
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'commerce'))

from commerce_core import Core
import marketplace_adapters
from platform_oauth import (
    MCP_ANNOTATIONS,
    PLATFORMS,
    READ_ONLY,
    SCHEMA,
    TOOL_SPECS,
    VAULT_FILENAME,
    PlatformOAuthVault,
    definitions,
)

# Distinct synthetic secret canaries used to prove zero secret leakage in MCP/SQLite/exceptions.
AMZ_CLIENT_ID = 'amzn1.application-oa2-client.synthetic001'
AMZ_CLIENT_SECRET = 'synthetic-amz-client-secret-canary-001'
AMZ_REFRESH = 'Atzr|synthetic-amz-refresh-token-canary-001'
AMZ_ACCESS_1 = 'Atza|synthetic-amz-access-token-v1-canary'
AMZ_ACCESS_2 = 'Atza|synthetic-amz-access-token-v2-canary'

ML_CLIENT_ID = '990011223344'
ML_CLIENT_SECRET = 'synthetic-ml-client-secret-canary-002'
ML_REFRESH_1 = 'TG-synthetic-ml-refresh-v1-canary-002'
ML_REFRESH_2 = 'TG-synthetic-ml-refresh-v2-rotated-canary'
ML_REFRESH_3 = 'TG-synthetic-ml-refresh-v3-rotated-canary'
ML_ACCESS_1 = 'APP_USR-synthetic-ml-access-v1-canary'
ML_ACCESS_2 = 'APP_USR-synthetic-ml-access-v2-canary'

TT_APP_KEY = 'synthetic-tt-app-key-003'
TT_APP_SECRET = 'synthetic-tt-app-secret-canary-003'
TT_REFRESH_1 = 'ROW_synthetic-tt-refresh-v1-canary'
TT_REFRESH_2 = 'ROW_synthetic-tt-refresh-v2-rotated'
TT_ACCESS_1 = 'ROW_synthetic-tt-access-v1-canary'


class FakeClock:
    def __init__(self, start=1_765_000_000.0):
        self.now = float(start)
        self._lock = threading.Lock()

    def __call__(self):
        with self._lock:
            return self.now

    def advance(self, seconds):
        with self._lock:
            self.now += float(seconds)
            return self.now


class PlatformOAuthVaultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / 'commerce.sqlite'
        self.core = Core(self.db_path)
        self.clock = FakeClock()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.core.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def _vault(self, transport=None, *, base_backoff=60, max_backoff=600):
        return PlatformOAuthVault(
            self.core,
            self.root,
            transport=transport,
            clock=self.clock,
            base_backoff_seconds=base_backoff,
            max_backoff_seconds=max_backoff,
        )

    def test_empty_status_is_zero_write_and_vault_file_enforces_0600_and_symlink_rejection(self):
        vault = self._vault()
        # Empty vault: status() must NOT create vault file or write SQLite rows.
        st0 = vault.status()
        self.assertEqual(st0['schema'], SCHEMA)
        self.assertFalse(st0['vault_present'])
        self.assertIsNone(st0['vault_mode'])
        self.assertEqual(st0['summary']['total'], 0)
        self.assertEqual(st0['connections'], [])
        self.assertEqual(st0['recent_audit'], [])
        self.assertTrue(st0['secrets_redacted'])
        self.assertTrue(st0['read_only'])
        self.assertFalse(st0['external_execution_allowed'])
        self.assertFalse((self.root / VAULT_FILENAME).exists())
        with self.core.db() as db:
            audit_rows = db.execute('SELECT COUNT(*) FROM platform_oauth_audit').fetchone()[0]
        self.assertEqual(audit_rows, 0)

        # Configure Amazon connection -> vault file is 0600, dir 0700, zero temp leftovers.
        vault.configure_connection(
            'amz-us-main',
            platform='amazon',
            market='US',
            client_id=AMZ_CLIENT_ID,
            client_secret=AMZ_CLIENT_SECRET,
            refresh_token=AMZ_REFRESH,
            access_token=AMZ_ACCESS_1,
            access_expires_at=self.clock() + 3600,
            label='Amazon US Main',
        )
        vault_file = self.root / VAULT_FILENAME
        self.assertTrue(vault_file.is_file())
        self.assertEqual(stat.S_IMODE(vault_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        self.assertFalse(any(p.name.startswith('.' + VAULT_FILENAME) for p in self.root.iterdir()))

        # Symlinked vault file (including dangling symlink) is rejected on both read & write.
        sym_dir = self.root / 'sym_state'
        sym_dir.mkdir()
        (sym_dir / VAULT_FILENAME).symlink_to(self.root / 'nonexistent_vault.json')
        sym_vault = PlatformOAuthVault(self.core, sym_dir, clock=self.clock)
        with self.assertRaisesRegex(ValueError, 'oauth_vault_symlink_rejected'):
            sym_vault.status()
        with self.assertRaisesRegex(ValueError, 'oauth_vault_symlink_rejected'):
            sym_vault.configure_connection(
                'amz-sym',
                platform='amazon',
                market='US',
                client_id=AMZ_CLIENT_ID,
                client_secret=AMZ_CLIENT_SECRET,
                refresh_token=AMZ_REFRESH,
            )

        # Corrupt vault file raises sanitized oauth_vault_corrupt without leaking raw secrets.
        bad_dir = self.root / 'corrupt_state'
        bad_dir.mkdir()
        (bad_dir / VAULT_FILENAME).write_text('{"client_secret": "' + AMZ_CLIENT_SECRET + '", broken', encoding='utf-8')
        bad_vault = PlatformOAuthVault(self.core, bad_dir, clock=self.clock)
        with self.assertRaises(ValueError) as ctx:
            bad_vault.status()
        self.assertEqual(str(ctx.exception), 'oauth_vault_corrupt')
        self.assertNotIn(AMZ_CLIENT_SECRET, str(ctx.exception))

        # Malformed connection entry inside valid JSON vault fails closed as oauth_vault_corrupt.
        bad_entry_dir = self.root / 'bad_entry_state'
        bad_entry_dir.mkdir()
        (bad_entry_dir / VAULT_FILENAME).write_text(
            json.dumps({
                'schema': 'commerce-platform-oauth-vault-v1',
                'vault_salt': '0' * 32,
                'connections': {'bad-1': {'connection_id': 'bad-1', 'platform': 'unknown_plat', 'market': 'US'}},
            }),
            encoding='utf-8',
        )
        bad_entry_vault = PlatformOAuthVault(self.core, bad_entry_dir, clock=self.clock)
        with self.assertRaisesRegex(ValueError, 'oauth_vault_corrupt'):
            bad_entry_vault.status()

        # Out-of-range numeric timestamp (OverflowError guard) and naive ISO datetime rejected.
        with self.assertRaisesRegex(ValueError, 'oauth_invalid_access_expires_at'):
            vault.configure_connection(
                'amz-bad-ts',
                platform='amazon',
                market='US',
                client_id=AMZ_CLIENT_ID,
                client_secret=AMZ_CLIENT_SECRET,
                refresh_token=AMZ_REFRESH,
                access_expires_at=1e20,
            )
        with self.assertRaisesRegex(ValueError, 'oauth_invalid_access_expires_at'):
            vault.configure_connection(
                'amz-naive-ts',
                platform='amazon',
                market='US',
                client_id=AMZ_CLIENT_ID,
                client_secret=AMZ_CLIENT_SECRET,
                refresh_token=AMZ_REFRESH,
                access_expires_at='2026-12-12T00:00:00',
            )

    def test_amazon_lwa_mercado_rotating_refresh_and_tiktok_refresh_ahead(self):
        requests_seen = []

        def fake_transport(req):
            requests_seen.append(req)
            plat = req['platform']
            if plat == 'amazon':
                self.assertEqual(req['method'], 'POST')
                self.assertEqual(req['url'], PLATFORMS['amazon']['token_url'])
                self.assertEqual(req['form']['grant_type'], 'refresh_token')
                return {
                    'status': 200,
                    'body': {'access_token': AMZ_ACCESS_2, 'expires_in': 3600, 'token_type': 'bearer'},
                }
            if plat == 'mercado':
                self.assertEqual(req['method'], 'POST')
                self.assertEqual(req['url'], PLATFORMS['mercado']['token_url'])
                sent_rt = req['form']['refresh_token']
                if sent_rt == ML_REFRESH_1:
                    return {
                        'status': 200,
                        'body': {'access_token': ML_ACCESS_1, 'refresh_token': ML_REFRESH_2, 'expires_in': 21600, 'token_type': 'Bearer'},
                    }
                if sent_rt == ML_REFRESH_2:
                    return {
                        'status': 200,
                        'body': {'access_token': ML_ACCESS_2, 'refresh_token': ML_REFRESH_3, 'expires_in': 21600, 'token_type': 'Bearer'},
                    }
                return {'status': 400, 'body': {'error': 'invalid_grant'}}
            if plat == 'tiktok':
                self.assertEqual(req['method'], 'GET')
                self.assertEqual(req['url'], PLATFORMS['tiktok']['token_url'])
                self.assertEqual(req['params']['app_key'], TT_APP_KEY)
                self.assertEqual(req['params']['app_secret'], TT_APP_SECRET)
                return {
                    'status': 200,
                    'body': {
                        'code': 0,
                        'message': 'success',
                        'data': {
                            'access_token': TT_ACCESS_1,
                            'access_token_expire_in': int(self.clock() + 86400),
                            'refresh_token': TT_REFRESH_2,
                            'refresh_token_expire_in': int(self.clock() + 30 * 86400),
                        },
                    },
                }
            raise AssertionError('unexpected platform ' + plat)

        vault = self._vault(transport=fake_transport)

        # 1. Amazon LWA (1h TTL, 300s refresh-ahead window).
        vault.configure_connection(
            'amz-us',
            platform='amazon',
            market='US',
            client_id=AMZ_CLIENT_ID,
            client_secret=AMZ_CLIENT_SECRET,
            refresh_token=AMZ_REFRESH,
            access_token=AMZ_ACCESS_1,
            access_expires_at=self.clock() + 3600,
        )
        # Valid outside refresh-ahead window -> cached, 0 HTTP calls.
        g1 = vault.get_access_token('amz-us')
        self.assertEqual(g1['access_token'], AMZ_ACCESS_1)
        self.assertFalse(g1['refreshed'])
        self.assertEqual(len(requests_seen), 0)

        # Advance into 300s refresh-ahead window (250s left) -> status='expiring_soon', triggers refresh.
        self.clock.advance(3350)
        self.assertEqual(vault.status(connection_id='amz-us')['connections'][0]['status'], 'expiring_soon')
        g2 = vault.get_access_token('amz-us')
        self.assertEqual(g2['access_token'], AMZ_ACCESS_2)
        self.assertTrue(g2['refreshed'])
        self.assertEqual(len(requests_seen), 1)
        self.assertEqual(vault.status(connection_id='amz-us')['connections'][0]['status'], 'valid')

        # 2. Mercado Libre (6h TTL, rotating refresh_token persisted atomically on every refresh).
        c_ml = vault.configure_connection(
            'ml-mx',
            platform='mercado',
            market='MX',
            client_id=ML_CLIENT_ID,
            client_secret=ML_CLIENT_SECRET,
            refresh_token=ML_REFRESH_1,
        )
        fp_rt_1 = c_ml['refresh_token_fingerprint']
        self.assertEqual(c_ml['status'], 'expired')
        self.assertEqual(c_ml['rotation_count'], 0)

        ml_g1 = vault.get_access_token('ml-mx')
        self.assertEqual(ml_g1['access_token'], ML_ACCESS_1)
        self.assertTrue(ml_g1['refreshed'])
        ml_st1 = vault.status(connection_id='ml-mx')['connections'][0]
        self.assertEqual(ml_st1['status'], 'valid')
        self.assertEqual(ml_st1['rotation_count'], 1)
        self.assertNotEqual(ml_st1['refresh_token_fingerprint'], fp_rt_1)

        # Advance into 900s refresh-ahead window -> must send rotated ML_REFRESH_2 and persist ML_REFRESH_3.
        self.clock.advance(21600 - 600)
        ml_g2 = vault.get_access_token('ml-mx')
        self.assertEqual(ml_g2['access_token'], ML_ACCESS_2)
        self.assertTrue(ml_g2['refreshed'])
        self.assertEqual(requests_seen[-1]['form']['refresh_token'], ML_REFRESH_2)
        ml_st2 = vault.status(connection_id='ml-mx')['connections'][0]
        self.assertEqual(ml_st2['rotation_count'], 2)
        self.assertNotEqual(ml_st2['refresh_token_fingerprint'], ml_st1['refresh_token_fingerprint'])

        # Reload fresh vault instance from disk to prove atomic durability of rotated refresh_token.
        reloaded = self._vault(transport=fake_transport)
        raw_disk = json.loads((self.root / VAULT_FILENAME).read_text(encoding='utf-8'))
        self.assertEqual(raw_disk['connections']['ml-mx']['refresh_token'], ML_REFRESH_3)
        self.assertEqual(reloaded.status(connection_id='ml-mx')['connections'][0]['rotation_count'], 2)

        # 3. TikTok Shop (GET with unix epoch expiry + optional refresh rotation).
        vault.configure_connection(
            'tt-us',
            platform='tiktok',
            market='US',
            client_id=TT_APP_KEY,
            client_secret=TT_APP_SECRET,
            refresh_token=TT_REFRESH_1,
        )
        tt_g1 = vault.get_access_token('tt-us')
        self.assertEqual(tt_g1['access_token'], TT_ACCESS_1)
        self.assertTrue(tt_g1['refreshed'])
        tt_st = vault.status(connection_id='tt-us')['connections'][0]
        self.assertEqual(tt_st['status'], 'valid')
        self.assertEqual(tt_st['rotation_count'], 1)
        self.assertIsNotNone(tt_st['refresh_expires_at'])

    def test_mercado_missing_rotated_refresh_token_fails_closed_without_wiping_old_token(self):
        def broken_ml_transport(req):
            return {'status': 200, 'body': {'access_token': ML_ACCESS_1, 'expires_in': 21600}}

        vault = self._vault(transport=broken_ml_transport)
        vault.configure_connection(
            'ml-br',
            platform='mercado',
            market='BR',
            client_id=ML_CLIENT_ID,
            client_secret=ML_CLIENT_SECRET,
            refresh_token=ML_REFRESH_1,
        )
        with self.assertRaisesRegex(ValueError, 'oauth_refresh_failed'):
            vault.get_access_token('ml-br')
        st = vault.status(connection_id='ml-br')['connections'][0]
        self.assertEqual(st['status'], 'refresh_failed')
        self.assertEqual(st['last_error_code'], 'oauth_rotated_refresh_token_missing')
        # Original refresh_token must still be intact on disk!
        raw_disk = json.loads((self.root / VAULT_FILENAME).read_text(encoding='utf-8'))
        self.assertEqual(raw_disk['connections']['ml-br']['refresh_token'], ML_REFRESH_1)

    def test_single_flight_concurrency_n_threads_one_refresh_and_per_connection_isolation(self):
        # Part A: 12 concurrent threads on ONE expiring Mercado Libre connection -> EXACTLY 1 refresh call.
        ml_calls = 0
        ml_calls_lock = threading.Lock()
        amz_entered = threading.Event()
        amz_release = threading.Event()
        ml_completed_while_amz_blocked = threading.Event()

        def concurrent_transport(req):
            nonlocal ml_calls
            if req['platform'] == 'mercado':
                with ml_calls_lock:
                    ml_calls += 1
                threading.Event().wait(0.06)
                if amz_entered.is_set() and not amz_release.is_set():
                    ml_completed_while_amz_blocked.set()
                return {
                    'status': 200,
                    'body': {'access_token': ML_ACCESS_1, 'refresh_token': ML_REFRESH_2, 'expires_in': 21600},
                }
            if req['platform'] == 'amazon':
                amz_entered.set()
                amz_release.wait(timeout=3.0)
                return {
                    'status': 200,
                    'body': {'access_token': AMZ_ACCESS_2, 'expires_in': 3600},
                }
            raise AssertionError('unexpected')

        vault = self._vault(transport=concurrent_transport)
        vault.configure_connection(
            'ml-single',
            platform='mercado',
            market='MX',
            client_id=ML_CLIENT_ID,
            client_secret=ML_CLIENT_SECRET,
            refresh_token=ML_REFRESH_1,
        )
        vault.configure_connection(
            'amz-parallel',
            platform='amazon',
            market='US',
            client_id=AMZ_CLIENT_ID,
            client_secret=AMZ_CLIENT_SECRET,
            refresh_token=AMZ_REFRESH,
        )
        vault.configure_connection(
            'ml-parallel',
            platform='mercado',
            market='CO',
            client_id=ML_CLIENT_ID,
            client_secret=ML_CLIENT_SECRET,
            refresh_token=ML_REFRESH_1,
        )

        # 12 threads hammer 'ml-single' simultaneously via token_provider().
        provider = vault.token_provider('ml-single')
        start_barrier = threading.Barrier(12)

        def worker(_):
            start_barrier.wait(timeout=5.0)
            return provider()

        with ThreadPoolExecutor(max_workers=12) as pool:
            grants = list(pool.map(worker, range(12)))

        self.assertEqual(ml_calls, 1)
        self.assertTrue(all(g['access_token'] == ML_ACCESS_1 for g in grants))
        self.assertEqual(sum(1 for g in grants if g['refreshed']), 1)
        self.assertEqual(sum(1 for g in grants if not g['refreshed']), 11)
        self.assertEqual(vault.status(connection_id='ml-single')['connections'][0]['rotation_count'], 1)

        # Part B: Simultaneous force_refresh=True across 6 threads also coalesces to 1 refresh.
        force_barrier = threading.Barrier(6)

        def force_worker(_):
            force_barrier.wait(timeout=5.0)
            return vault.get_access_token('ml-single', force_refresh=True)

        with ThreadPoolExecutor(max_workers=6) as pool:
            force_grants = list(pool.map(force_worker, range(6)))
        self.assertEqual(ml_calls, 2)
        self.assertEqual(sum(1 for g in force_grants if g['refreshed']), 1)

        # Part C: Per-connection isolation — slow refresh on 'amz-parallel' must NOT block 'ml-parallel',
        # and neither concurrent vault write may clobber the other!
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_amz = pool.submit(vault.get_access_token, 'amz-parallel')
            self.assertTrue(amz_entered.wait(timeout=2.0))
            ml_par_grant = vault.get_access_token('ml-parallel')
            self.assertEqual(ml_par_grant['access_token'], ML_ACCESS_1)
            self.assertTrue(ml_completed_while_amz_blocked.is_set())
            amz_release.set()
            amz_par_grant = fut_amz.result(timeout=3.0)
            self.assertEqual(amz_par_grant['access_token'], AMZ_ACCESS_2)

        raw_disk = json.loads((self.root / VAULT_FILENAME).read_text(encoding='utf-8'))
        self.assertEqual(raw_disk['connections']['amz-parallel']['access_token'], AMZ_ACCESS_2)
        self.assertEqual(raw_disk['connections']['ml-parallel']['access_token'], ML_ACCESS_1)
        self.assertEqual(raw_disk['connections']['ml-parallel']['refresh_token'], ML_REFRESH_2)

    def test_fail_closed_backoff_no_retry_storm_revocation_and_reauthorization(self):
        calls = []
        mode = {'next': '503'}

        def flaky_transport(req):
            calls.append(req)
            m = mode['next']
            if m == '503':
                raise RuntimeError(f'upstream exploded with secret={AMZ_CLIENT_SECRET} rt={AMZ_REFRESH}')
            if m == '429':
                return {'status': 429, 'body': {'error': 'rate_limit_exceeded'}, 'headers': {'Retry-After': '180'}}
            if m == 'revoked':
                return {'status': 400, 'body': {'error': 'invalid_grant', 'error_description': 'refresh token revoked'}}
            if m == 'ok':
                return {'status': 200, 'body': {'access_token': AMZ_ACCESS_2, 'expires_in': 3600}}
            raise AssertionError(m)

        vault = self._vault(transport=flaky_transport, base_backoff=60, max_backoff=600)
        vault.configure_connection(
            'amz-de',
            platform='amazon',
            market='DE',
            client_id=AMZ_CLIENT_ID,
            client_secret=AMZ_CLIENT_SECRET,
            refresh_token=AMZ_REFRESH,
        )

        # 1. First failure enters refresh_failed + 60s backoff, scrubbing secret from exception.
        with self.assertRaises(ValueError) as exc1:
            vault.get_access_token('amz-de')
        self.assertEqual(str(exc1.exception), 'oauth_refresh_failed')
        self.assertNotIn(AMZ_CLIENT_SECRET, str(exc1.exception))
        self.assertEqual(len(calls), 1)

        st1 = vault.status(connection_id='amz-de')['connections'][0]
        self.assertEqual(st1['status'], 'refresh_failed')
        self.assertEqual(st1['failure_count'], 1)
        self.assertEqual(st1['retry_after_seconds'], 60)
        self.assertEqual(st1['last_error_code'], 'oauth_transport_error')

        # 2. Retry storm check: 8 concurrent callers during backoff -> 0 upstream calls!
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(vault.get_access_token, 'amz-de') for _ in range(8)]
            for fut in futs:
                with self.assertRaisesRegex(ValueError, 'oauth_refresh_backoff'):
                    fut.result()
        self.assertEqual(len(calls), 1)

        # 3. After 61s, retry runs -> 429 with Retry-After: 180 honors 180s cooldown (> 120s exp backoff).
        self.clock.advance(61)
        mode['next'] = '429'
        with self.assertRaisesRegex(ValueError, 'oauth_refresh_failed'):
            vault.get_access_token('amz-de')
        self.assertEqual(len(calls), 2)
        st2 = vault.status(connection_id='amz-de')['connections'][0]
        self.assertEqual(st2['failure_count'], 2)
        self.assertEqual(st2['retry_after_seconds'], 180)

        # 4. After 181s, deterministic invalid_grant -> transitions to revoked and NEVER auto-retries!
        self.clock.advance(181)
        mode['next'] = 'revoked'
        with self.assertRaisesRegex(ValueError, 'oauth_token_revoked'):
            vault.get_access_token('amz-de')
        self.assertEqual(len(calls), 3)
        st3 = vault.status(connection_id='amz-de')['connections'][0]
        self.assertEqual(st3['status'], 'revoked')
        self.assertTrue(st3['reauthorization_required'])
        self.assertEqual(st3['last_error_code'], 'oauth_revoked:invalid_grant')

        self.clock.advance(86400 * 7)
        with self.assertRaisesRegex(ValueError, 'oauth_token_revoked'):
            vault.get_access_token('amz-de')
        self.assertEqual(len(calls), 3)

        # Updating only label does NOT un-revoke.
        vault.configure_connection('amz-de', platform='amazon', market='DE', label='Still Revoked')
        self.assertEqual(vault.status(connection_id='amz-de')['connections'][0]['status'], 'revoked')

        # Re-authorizing with a new refresh_token clears revoked and succeeds cleanly.
        mode['next'] = 'ok'
        vault.configure_connection(
            'amz-de',
            platform='amazon',
            market='DE',
            refresh_token='Atzr|synthetic-amz-refresh-token-reauth-999',
        )
        grant = vault.get_access_token('amz-de')
        self.assertEqual(grant['access_token'], AMZ_ACCESS_2)
        self.assertEqual(len(calls), 4)

        # 5. Expired refresh_token_expires_at fails closed without upstream HTTP call.
        vault.configure_connection(
            'tt-expired-rt',
            platform='tiktok',
            market='UK',
            client_id=TT_APP_KEY,
            client_secret=TT_APP_SECRET,
            refresh_token=TT_REFRESH_1,
            refresh_expires_at=self.clock() - 10,
        )
        with self.assertRaisesRegex(ValueError, 'oauth_refresh_token_expired'):
            vault.get_access_token('tt-expired-rt')
        self.assertEqual(len(calls), 4)
        self.assertTrue(vault.status(connection_id='tt-expired-rt')['connections'][0]['reauthorization_required'])

        # 6. Manual revocation clears cached access_token immediately.
        rev_view = vault.revoke_connection('amz-de', reason='operator_rotated_app')
        self.assertEqual(rev_view['status'], 'revoked')
        self.assertFalse(rev_view['credentials_present']['access_token'])
        with self.assertRaisesRegex(ValueError, 'oauth_token_revoked'):
            vault.get_access_token('amz-de')

        # 7. TikTok revocation error code 36004005 transitions to revoked without retry.
        tt_rev_calls = []
        tt_vault = self._vault(
            transport=lambda req: (
                tt_rev_calls.append(req),
                {'status': 200, 'body': {'code': 36004005, 'message': 'refresh token expired'}},
            )[1]
        )
        tt_vault.configure_connection(
            'tt-rev',
            platform='tiktok',
            market='US',
            client_id=TT_APP_KEY,
            client_secret=TT_APP_SECRET,
            refresh_token=TT_REFRESH_1,
        )
        with self.assertRaisesRegex(ValueError, 'oauth_token_revoked'):
            tt_vault.get_access_token('tt-rev')
        self.assertEqual(len(tt_rev_calls), 1)
        self.assertEqual(tt_vault.status(connection_id='tt-rev')['connections'][0]['last_error_code'], 'oauth_revoked:tiktok_36004005')
        with self.assertRaisesRegex(ValueError, 'oauth_token_revoked'):
            tt_vault.get_access_token('tt-rev')
        self.assertEqual(len(tt_rev_calls), 1)

    def test_zero_secrets_or_host_paths_in_mcp_status_and_raw_sqlite_bytes(self):
        def ok_transport(req):
            if req['platform'] == 'mercado':
                return {
                    'status': 200,
                    'body': {'access_token': ML_ACCESS_1, 'refresh_token': ML_REFRESH_2, 'expires_in': 21600},
                }
            return {'status': 200, 'body': {'access_token': AMZ_ACCESS_2, 'expires_in': 3600}}

        vault = self._vault(transport=ok_transport)
        vault.configure_connection(
            'amz-sec',
            platform='amazon',
            market='US',
            client_id=AMZ_CLIENT_ID,
            client_secret=AMZ_CLIENT_SECRET,
            refresh_token=AMZ_REFRESH,
            access_token=AMZ_ACCESS_1,
            access_expires_at=self.clock() + 100,
        )
        vault.configure_connection(
            'ml-sec',
            platform='mercado',
            market='MX',
            client_id=ML_CLIENT_ID,
            client_secret=ML_CLIENT_SECRET,
            refresh_token=ML_REFRESH_1,
        )
        vault.get_access_token('amz-sec')
        vault.get_access_token('ml-sec')

        status_json = json.dumps(vault.invoke('commerce_platform_oauth_status', {}), ensure_ascii=False)
        self.assertNotIn(str(self.root), status_json)
        self.assertNotIn(VAULT_FILENAME, status_json)

        canaries = (
            AMZ_CLIENT_ID,
            AMZ_CLIENT_SECRET,
            AMZ_REFRESH,
            AMZ_ACCESS_1,
            AMZ_ACCESS_2,
            ML_CLIENT_ID,
            ML_CLIENT_SECRET,
            ML_REFRESH_1,
            ML_REFRESH_2,
            ML_ACCESS_1,
        )
        for secret in canaries:
            self.assertNotIn(secret, status_json)

        # Flush SQLite WAL and inspect EVERY raw byte of the SQLite database & WAL files!
        with self.core.db() as db:
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        raw_db_bytes = self.db_path.read_bytes()
        wal_path = Path(str(self.db_path) + '-wal')
        if wal_path.exists():
            raw_db_bytes += wal_path.read_bytes()
        for secret in canaries:
            self.assertNotIn(secret.encode('utf-8'), raw_db_bytes)

    def test_marketplace_adapters_token_provider_hook_and_fail_closed_guards(self):
        refresh_calls = []

        def transport(req):
            refresh_calls.append(req['platform'])
            if req['platform'] == 'amazon':
                return {'status': 200, 'body': {'access_token': AMZ_ACCESS_2, 'expires_in': 3600}}
            if req['platform'] == 'mercado':
                return {'status': 200, 'body': {'access_token': ML_ACCESS_1, 'refresh_token': ML_REFRESH_2, 'expires_in': 21600}}
            return {
                'status': 200,
                'body': {'code': 0, 'data': {'access_token': TT_ACCESS_1, 'access_token_expire_in': int(self.clock() + 3600)}},
            }

        vault = self._vault(transport=transport)
        vault.configure_connection('amz-na', platform='amazon', market='US', client_id=AMZ_CLIENT_ID, client_secret=AMZ_CLIENT_SECRET, refresh_token=AMZ_REFRESH)
        vault.configure_connection('ml-mx', platform='mercado', market='MX', client_id=ML_CLIENT_ID, client_secret=ML_CLIENT_SECRET, refresh_token=ML_REFRESH_1)
        vault.configure_connection('tt-us', platform='tiktok', market='US', client_id=TT_APP_KEY, client_secret=TT_APP_SECRET, refresh_token=TT_REFRESH_1)

        # Invalid/write/SSRF request must fail BEFORE calling token_provider (0 refreshes!).
        with self.assertRaisesRegex(ValueError, 'method_not_allowed'):
            marketplace_adapters.prepare_authorized_readonly_request(
                'amazon', 'DELETE', '/orders/v0/orders', token_provider=vault.token_provider('amz-na')
            )
        with self.assertRaisesRegex(ValueError, 'host_not_allowed'):
            marketplace_adapters.prepare_authorized_readonly_request(
                'amazon', 'GET', 'https://evil.example/orders/v0/orders', token_provider=vault.token_provider('amz-na')
            )
        self.assertEqual(refresh_calls, [])

        # Valid read-only requests attach exact platform auth headers via token_provider().
        amz_req = marketplace_adapters.prepare_authorized_readonly_request(
            'amazon', 'GET', '/orders/v0/orders', token_provider=vault.token_provider('amz-na')
        )
        self.assertEqual(amz_req['headers'], {'x-amz-access-token': AMZ_ACCESS_2})
        self.assertTrue(amz_req['auth_attached'])
        self.assertTrue(amz_req['read_only'])

        ml_req = marketplace_adapters.prepare_authorized_readonly_request(
            'mercado', 'GET', '/orders/search', token_provider=vault.token_provider('ml-mx')
        )
        self.assertEqual(ml_req['headers'], {'Authorization': f'Bearer {ML_ACCESS_1}'})

        tt_req = marketplace_adapters.prepare_authorized_readonly_request(
            'tiktok', 'GET', '/finance/202309/statements', token_provider=vault.token_provider('tt-us')
        )
        self.assertEqual(tt_req['headers'], {'x-tts-access-token': TT_ACCESS_1})

        # Cross-platform token confusion rejected fail-closed!
        with self.assertRaisesRegex(ValueError, 'oauth_platform_mismatch'):
            marketplace_adapters.prepare_authorized_readonly_request(
                'mercado', 'GET', '/orders/search', token_provider=vault.token_provider('amz-na')
            )

        # Header injection via control char in token rejected!
        with self.assertRaisesRegex(ValueError, 'oauth_invalid_token_grant'):
            marketplace_adapters.prepare_authorized_readonly_request(
                'amazon', 'GET', '/orders/v0/orders', token_provider=lambda: 'bad\r\nX-Injected: 1'
            )

    def test_mcp_tool_specs_and_status_filtering(self):
        self.assertEqual(len(TOOL_SPECS), 1)
        self.assertEqual(TOOL_SPECS[0]['name'], 'commerce_platform_oauth_status')
        self.assertEqual(READ_ONLY, frozenset({'commerce_platform_oauth_status'}))
        self.assertEqual(MCP_ANNOTATIONS['commerce_platform_oauth_status'], {
            'readOnlyHint': True,
            'destructiveHint': False,
            'openWorldHint': False,
        })

        def fake_schema(props=None, req=None):
            return {'type': 'object', 'properties': props or {}, 'required': req or [], 'additionalProperties': False}

        defs = definitions(fake_schema, {'type': 'string'})
        self.assertEqual(len(defs), 1)
        self.assertEqual(defs[0][0], 'commerce_platform_oauth_status')

        vault = self._vault()
        vault.configure_connection('amz-1', platform='amazon', market='US', client_id=AMZ_CLIENT_ID, client_secret=AMZ_CLIENT_SECRET, refresh_token=AMZ_REFRESH)
        vault.configure_connection('ml-1', platform='mercado', market='MX', client_id=ML_CLIENT_ID, client_secret=ML_CLIENT_SECRET, refresh_token=ML_REFRESH_1)

        only_ml = vault.invoke('commerce_platform_oauth_status', {'platform': 'mercado', 'include_audit': False})
        self.assertEqual(only_ml['summary']['total'], 1)
        self.assertEqual(only_ml['connections'][0]['connection_id'], 'ml-1')
        self.assertEqual(only_ml['recent_audit'], [])

        with self.assertRaisesRegex(ValueError, 'invalid_arguments'):
            vault.invoke('commerce_platform_oauth_status', {'unknown': 1})
        with self.assertRaisesRegex(ValueError, 'unknown_tool'):
            vault.invoke('commerce_platform_oauth_write', {})

        # definitions() works with default schema=None and returns deep copies isolated from TOOL_SPECS.
        default_defs = definitions()
        self.assertEqual(len(default_defs), 1)
        default_defs[0][2]['properties']['platform']['enum'].append('mutated')
        default_defs[0][2]['required'].append('platform')
        self.assertNotIn('mutated', TOOL_SPECS[0]['input_schema']['properties']['platform']['enum'])
        self.assertEqual(TOOL_SPECS[0]['input_schema']['required'], [])

        custom_defs = definitions(fake_schema, {'type': 'string'})
        custom_defs[0][2]['properties']['platform']['enum'].append('mutated2')
        self.assertNotIn('mutated2', TOOL_SPECS[0]['input_schema']['properties']['platform']['enum'])

    def test_reauthorization_clears_expired_refresh_expiry_and_credential_rotation_clears_stale_access_token(self):
        calls = []

        def transport(req):
            calls.append(req)
            if req['platform'] == 'tiktok':
                return {
                    'status': 200,
                    'body': {
                        'code': 0,
                        'data': {
                            'access_token': TT_ACCESS_1,
                            'access_token_expire_in': int(self.clock() + 3600),
                            'refresh_token': TT_REFRESH_2,
                        },
                    },
                }
            return {'status': 200, 'body': {'access_token': AMZ_ACCESS_2, 'expires_in': 3600}}

        vault = self._vault(transport=transport)

        # 1. Expired refresh_expires_at is cleared when reauthorized with a new refresh_token and omitted refresh_expires_at.
        vault.configure_connection(
            'tt-reauth',
            platform='tiktok',
            market='US',
            client_id=TT_APP_KEY,
            client_secret=TT_APP_SECRET,
            refresh_token=TT_REFRESH_1,
            refresh_expires_at=self.clock() - 50,
        )
        expired_st = vault.status(connection_id='tt-reauth')['connections'][0]
        self.assertEqual(expired_st['status'], 'expired')
        self.assertTrue(expired_st['reauthorization_required'])
        with self.assertRaisesRegex(ValueError, 'oauth_refresh_token_expired'):
            vault.get_access_token('tt-reauth')

        reauth_st = vault.configure_connection(
            'tt-reauth',
            platform='tiktok',
            market='US',
            refresh_token=TT_REFRESH_2,
            access_token=TT_ACCESS_1,
            access_expires_at=self.clock() + 7200,
        )
        self.assertIsNone(reauth_st['refresh_expires_at'])
        self.assertEqual(reauth_st['status'], 'valid')
        self.assertFalse(reauth_st['reauthorization_required'])
        self.assertEqual(reauth_st['rotation_count'], 1)
        self.assertEqual(vault.get_access_token('tt-reauth')['access_token'], TT_ACCESS_1)
        self.assertEqual(len(calls), 0)

        # Reauthorizing with a new refresh_token and NO access_token also clears expired refresh_expires_at and refreshes cleanly.
        vault.configure_connection(
            'tt-reauth',
            platform='tiktok',
            market='US',
            refresh_expires_at=self.clock() - 10,
        )
        self.assertTrue(vault.status(connection_id='tt-reauth')['connections'][0]['reauthorization_required'])
        vault.configure_connection(
            'tt-reauth',
            platform='tiktok',
            market='US',
            refresh_token=TT_REFRESH_1,
        )
        st_cleared = vault.status(connection_id='tt-reauth')['connections'][0]
        self.assertIsNone(st_cleared['refresh_expires_at'])
        self.assertFalse(st_cleared['reauthorization_required'])
        self.assertFalse(st_cleared['credentials_present']['access_token'])
        grant_tt = vault.get_access_token('tt-reauth')
        self.assertTrue(grant_tt['refreshed'])
        self.assertEqual(grant_tt['access_token'], TT_ACCESS_1)
        self.assertEqual(len(calls), 1)

        # 2. Rotating credentials (refresh_token or client_secret) without access_token clears stale access_token.
        vault.configure_connection(
            'amz-rot',
            platform='amazon',
            market='US',
            client_id=AMZ_CLIENT_ID,
            client_secret=AMZ_CLIENT_SECRET,
            refresh_token=AMZ_REFRESH,
            access_token=AMZ_ACCESS_1,
            access_expires_at=self.clock() + 3600,
            refresh_expires_at=self.clock() + 86400,
        )
        self.assertEqual(vault.get_access_token('amz-rot')['access_token'], AMZ_ACCESS_1)

        # Metadata-only label edit preserves cached access_token & refresh_expires_at.
        label_st = vault.configure_connection('amz-rot', platform='amazon', market='US', label='Renamed')
        self.assertTrue(label_st['credentials_present']['access_token'])
        self.assertIsNotNone(label_st['refresh_expires_at'])
        self.assertEqual(vault.get_access_token('amz-rot')['access_token'], AMZ_ACCESS_1)

        # Rotating client_secret clears stale access_token while preserving refresh_expires_at.
        secret_rot_st = vault.configure_connection(
            'amz-rot',
            platform='amazon',
            market='US',
            client_secret='synthetic-amz-client-secret-canary-v2',
        )
        self.assertFalse(secret_rot_st['credentials_present']['access_token'])
        self.assertIsNone(secret_rot_st['access_expires_at'])
        self.assertIsNotNone(secret_rot_st['refresh_expires_at'])

        # Rotating refresh_token clears stale access_token so next get_access_token refreshes with new credentials.
        new_amz_refresh = 'Atzr|synthetic-amz-refresh-token-canary-v2'
        vault.configure_connection(
            'amz-rot',
            platform='amazon',
            market='US',
            access_token=AMZ_ACCESS_1,
            access_expires_at=self.clock() + 3600,
        )
        rot_st = vault.configure_connection(
            'amz-rot',
            platform='amazon',
            market='US',
            refresh_token=new_amz_refresh,
        )
        self.assertFalse(rot_st['credentials_present']['access_token'])
        self.assertIsNone(rot_st['refresh_expires_at'])
        grant_amz = vault.get_access_token('amz-rot')
        self.assertTrue(grant_amz['refreshed'])
        self.assertEqual(grant_amz['access_token'], AMZ_ACCESS_2)
        self.assertEqual(calls[-1]['form']['refresh_token'], new_amz_refresh)

    def test_upstream_refresh_rotation_clears_stale_refresh_expiry_and_short_ttl_single_flight(self):
        # 1. Upstream rotates refresh_token without refresh_token_expires_in -> prior refresh_expires_ts cleared.
        ml_calls = []

        def ml_rot_transport(req):
            ml_calls.append(req['form']['refresh_token'])
            if req['form']['refresh_token'] == ML_REFRESH_1:
                return {'status': 200, 'body': {'access_token': ML_ACCESS_1, 'refresh_token': ML_REFRESH_2, 'expires_in': 3600}}
            return {'status': 200, 'body': {'access_token': ML_ACCESS_2, 'refresh_token': ML_REFRESH_3, 'expires_in': 3600}}

        vault = self._vault(transport=ml_rot_transport)
        vault.configure_connection(
            'ml-rot-exp',
            platform='mercado',
            market='MX',
            client_id=ML_CLIENT_ID,
            client_secret=ML_CLIENT_SECRET,
            refresh_token=ML_REFRESH_1,
            refresh_expires_at=self.clock() + 500,
        )
        g1 = vault.get_access_token('ml-rot-exp')
        self.assertEqual(g1['access_token'], ML_ACCESS_1)
        st1 = vault.status(connection_id='ml-rot-exp')['connections'][0]
        self.assertIsNone(st1['refresh_expires_at'])
        self.assertEqual(st1['rotation_count'], 1)

        # Advance well past original refresh_expires_at (+500) and access expiry (+3600): must refresh cleanly!
        self.clock.advance(4000)
        g2 = vault.get_access_token('ml-rot-exp')
        self.assertTrue(g2['refreshed'])
        self.assertEqual(g2['access_token'], ML_ACCESS_2)
        self.assertEqual(ml_calls, [ML_REFRESH_1, ML_REFRESH_2])

        # 2. Short-lived access token (expires_in <= refresh_ahead_seconds) still coalesces to 1 concurrent refresh.
        short_calls = 0
        short_lock = threading.Lock()

        def short_ttl_transport(_req):
            nonlocal short_calls
            with short_lock:
                short_calls += 1
            threading.Event().wait(0.08)
            return {
                'status': 200,
                'body': {'access_token': ML_ACCESS_1, 'refresh_token': ML_REFRESH_2, 'expires_in': 180},
            }

        short_vault = self._vault(transport=short_ttl_transport)
        short_vault.configure_connection(
            'ml-short',
            platform='mercado',
            market='MX',
            client_id=ML_CLIENT_ID,
            client_secret=ML_CLIENT_SECRET,
            refresh_token=ML_REFRESH_1,
            refresh_ahead_seconds=900,
        )
        barrier = threading.Barrier(5)

        def short_worker(_):
            barrier.wait(timeout=5.0)
            return short_vault.get_access_token('ml-short')

        with ThreadPoolExecutor(max_workers=5) as pool:
            grants = list(pool.map(short_worker, range(5)))

        self.assertEqual(short_calls, 1)
        self.assertTrue(all(g['access_token'] == ML_ACCESS_1 for g in grants))
        self.assertEqual(sum(1 for g in grants if g['refreshed']), 1)
        self.assertEqual(sum(1 for g in grants if not g['refreshed']), 4)
        self.assertEqual(short_vault.status(connection_id='ml-short')['connections'][0]['status'], 'expiring_soon')

    def test_tampered_vault_entries_rejected_as_corrupt(self):
        vault = self._vault()
        vault.configure_connection(
            'ml-check',
            platform='mercado',
            market='MX',
            client_id=ML_CLIENT_ID,
            client_secret=ML_CLIENT_SECRET,
            refresh_token=ML_REFRESH_1,
            access_token=ML_ACCESS_1,
            access_expires_at=self.clock() + 3600,
        )
        vault_file = self.root / VAULT_FILENAME
        baseline = json.loads(vault_file.read_text(encoding='utf-8'))

        tamper_cases = [
            ('market', 'US'),  # unsupported market for mercado
            ('status', 'compromised'),  # invalid status enum
            ('access_token', 12345),  # non-string secret
            ('access_token', 'APP_USR-bad\r\nX-Injected: 1'),  # CRLF control char
            ('label', 'x' * 121),  # exceeds max_len=120
        ]
        for field, bad_val in tamper_cases:
            with self.subTest(field=field, bad_val=bad_val):
                tampered = json.loads(json.dumps(baseline))
                tampered['connections']['ml-check'][field] = bad_val
                vault_file.write_text(json.dumps(tampered), encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'oauth_vault_corrupt'):
                    vault.status()


if __name__ == '__main__':
    unittest.main()
