"""Source and gate scope shared by the verifier and the local acceptance index."""
import hashlib
import json
import os
from pathlib import Path

IGNORED = {'node_modules', '__pycache__', '.git', 'venv', '.venv', 'dist', 'build', 'coverage'}
EXTENSIONS = {'.py', '.js', '.mjs', '.cjs', '.ts', '.tsx', '.css', '.html', '.json', '.webmanifest', '.txt', '.md', '.svg', '.yaml', '.yml', '.xml'}
# Data files a suite reads at import time; they must travel with the tests that need them.
FIXTURE_SUFFIXES = {'.xml', '.json', '.txt', '.csv'}
GATES = ['python-dependencies', 'node-dependencies', 'browser-dependencies', 'verifier-tests',
         'overview-docs', 'static', 'generated-sync', 'types', 'frontend-unit', 'python-unit',
         'browser-interaction']


def required_gate_ids(profile):
    if profile not in ('fast', 'full'):
        raise ValueError('unknown verification profile')
    gates = list(GATES)
    if profile == 'full':
        gates.extend(['operating-control-browser', 'acceptance-index-browser', 'operating-loop-browser', 'catalog-library-browser',
                      'product-research-browser', 'ozon-wizard-browser', 'team-access-browser',
                      'mobile-pwa-browser', 'model-evaluation-browser', 'fulfillment-browser',
                      'product-identity-browser', 'settlement-browser',
                      'message-delivery-browser', 'product-decision-browser',
                      'live-setup-browser', 'business-completion-browser',
                      'listing-submission-browser', 'listing-submission-unknown-browser',
                      'listing-submission-first-trial-browser'])
    return gates


def source_paths(root):
    # Never traverse a private state directory, dependencies or symlinked trees.
    for base in ('commerce', 'crawlers', 'design', 'docs', 'monitor', 'scripts'):
        directory = root / base
        if directory.is_symlink():
            raise ValueError('source symlink is not allowed: ' + base)
        for folder, dirs, files in os.walk(directory, followlinks=False):
            for name in dirs[:]:
                child = Path(folder) / name
                if name.startswith('.') or name in IGNORED:
                    dirs.remove(name)
                elif child.is_symlink():
                    raise ValueError('source directory symlink is not allowed')
            for name in sorted(files):
                p = Path(folder) / name
                if name.startswith('.') or p.suffix not in EXTENSIONS:
                    continue
                rel = p.relative_to(root)
                # These are generated host connections, not portable source.
                # Keep any actual integration code visible to verification.
                if rel.as_posix() in {'commerce/integrations/mcp.json', 'commerce/integrations/hermes.json', 'commerce/integrations/codex.toml'}:
                    continue
                # The multi-session coordination log is appended to while checks run and is
                # read by no code or test; counting it voided otherwise clean receipts.
                if rel.as_posix() == 'commerce/WORK_COORDINATION.md':
                    continue
                # QA JSON/PNG/logs are previous run evidence, never inputs.
                if 'qa' in rel.parts and p.suffix not in {'.py', '.mjs', '.js', '.cjs'}:
                    if not (p.suffix in FIXTURE_SUFFIXES and 'fixtures' in rel.parts):
                        continue
                if p.is_symlink():
                    raise ValueError('source symlink is not allowed: ' + str(rel))
                yield rel
    for name in ('Makefile', 'LICENSE', 'OPEN_SOURCE.md', 'scripts/verify.py', 'docs/VERIFYING.md'):
        p = root / name
        if p.is_symlink():
            raise ValueError('source symlink is not allowed: ' + name)
        if p.is_file():
            yield Path(name)


def source_hashes(root):
    return {str(p): hashlib.sha256((root / p).read_bytes()).hexdigest() for p in sorted(source_paths(root))}


def changed_files(before, after):
    return sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))


def source_fingerprint(source_manifest):
    return hashlib.sha256(json.dumps(source_manifest, sort_keys=True).encode()).hexdigest()
