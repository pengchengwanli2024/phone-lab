"""Project a builder receipt against the exact source scope it tested."""

import hashlib
import json
from pathlib import Path
import re

from verification_scope import changed_files, required_gate_ids, source_fingerprint, source_hashes


SHA256 = re.compile(r'[a-f0-9]{64}')
RUN_ID = re.compile(r'[A-Za-z0-9_-]{1,120}')


def _source_binding(root, receipt, document_sha256, evidence_paths):
    manifest = receipt.get('source_hashes')
    fingerprint = receipt.get('source_fingerprint_sha256')
    if manifest is None and fingerprint is None:
        return {'status': 'unbound'}
    if (
        not isinstance(manifest, dict)
        or not manifest
        or any(not isinstance(value, str) or not SHA256.fullmatch(value) for value in manifest.values())
        or source_fingerprint(manifest) != fingerprint
    ):
        return {'status': 'invalid'}
    try:
        current = source_hashes(root)
    except (OSError, ValueError):
        return {'status': 'unverifiable'}
    if document_sha256 is not None and current.get('docs/project-overview/产品需求规格说明书.md') != document_sha256:
        return {'status': 'unverifiable'}
    changes = changed_files(manifest, current)
    return {
        'status': 'changed' if changes else 'matched',
        'files_in_receipt': len(manifest),
        'changed_files': len(changes),
        'changed_evidence_paths': sorted(set(changes).intersection(evidence_paths)),
    }


def read_engineering_receipt(root: Path, path: Path, synthetic: bool, document_sha256=None, evidence_paths=()):
    base = {'available': False, 'synthetic': synthetic}
    if not path.is_file() or path.is_symlink():
        return {**base, 'status': 'not_recorded'}
    try:
        raw = path.read_bytes()
        receipt = json.loads(raw)
        if not isinstance(receipt, dict):
            raise ValueError('invalid engineering receipt')
        gates, commands = receipt.get('required_gates'), receipt.get('commands')
        if not isinstance(gates, list) or not isinstance(commands, list):
            raise ValueError('invalid engineering gates')
        if any(not isinstance(gate, str) for gate in gates) or any(
            not isinstance(row, dict) or not isinstance(row.get('id'), str) for row in commands
        ):
            raise ValueError('invalid engineering gates')
        passed = {row['id'] for row in commands if row.get('status') == 'passed' and row.get('exit_code') == 0}
        python = receipt.get('python_tests')
        python = python if isinstance(python, dict) else {}
        frontend = receipt.get('frontend_tests')
        frontend = frontend if isinstance(frontend, dict) else {}
        network = receipt.get('unexpected_network_denials', [])
        drift = receipt.get('source_drift', [])
        not_run = receipt.get('not_run', [])
        if not isinstance(drift, list) or not isinstance(not_run, list) or (
            type(network) is not int and not isinstance(network, list)
        ):
            raise ValueError('invalid isolation status')
        network_denials = network if type(network) is int else len(network)
        if network_denials < 0:
            raise ValueError('invalid isolation status')
        profile = receipt.get('profile')
        recorded_status = receipt.get('verification_status')
        status = recorded_status if recorded_status in ('failed', 'interrupted') else 'unknown'
        binding = {'status': 'not_checked'}
        if receipt.get('status') == 'working':
            status = 'in_progress'
        elif recorded_status == 'passed':
            expected = required_gate_ids(profile)
            complete = (
                len(gates) == len(expected) == len(commands)
                and set(gates) == passed == set(expected)
                and type(receipt.get('exit_code')) is int
                and receipt['exit_code'] == 0
                and not drift and not not_run and not network_denials
                and receipt.get('scratch_cleaned') is True
            )
            status = 'incomplete'
            if complete:
                binding = _source_binding(root, receipt, document_sha256, evidence_paths)
                status = {
                    'matched': 'fixture_passed' if synthetic else 'passed',
                    'changed': 'stale',
                    'unbound': 'unbound',
                    'invalid': 'invalid',
                    'unverifiable': 'unverifiable',
                }[binding['status']]
        run_id = receipt.get('run_id')
        return {
            'status': status,
            'recorded_status': recorded_status if recorded_status in ('passed', 'failed', 'interrupted') else None,
            'available': True,
            'synthetic': synthetic,
            'run_id': run_id if isinstance(run_id, str) and RUN_ID.fullmatch(run_id) else None,
            'profile': profile if profile in ('full', 'fast') else None,
            'required_gates': len(gates),
            'passed_gates': len(passed & set(gates)),
            'python_tests': python.get('tests_run'),
            'python_modules': len(python.get('modules') or []),
            'frontend_tests': frontend.get('tests'),
            'source_drift': len(drift),
            'source_binding': binding,
            'not_run': len(not_run),
            'network_denials': network_denials,
            'scratch_cleaned': receipt.get('scratch_cleaned') is True,
            'finished_at': receipt.get('finished_at'),
            'sha256': hashlib.sha256(raw).hexdigest(),
        }
    except (OSError, TypeError, ValueError):
        return {**base, 'status': 'invalid'}
