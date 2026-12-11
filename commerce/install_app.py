"""Install the local commerce application into a new directory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from state_migration import new_directory

PROJECT = Path(__file__).resolve().parents[1]
COMPONENTS = ('commerce', 'crawlers', 'docs', 'scripts', 'monitor', 'creative', '.agents/skills')


def install_skill_sources(stage, source):
    """Install only pinned references and repository notices for offline use."""
    source = source.resolve()
    catalogue = json.loads((stage/'commerce/sealeap/catalogue.json').read_text())
    destination = stage/'.local/sealeap-sources'
    entries = {}
    for skill in catalogue['skills']:
        folder = Path(skill['repo']) / Path(skill['path']).parent
        for entry in skill['files']:
            entries[folder / entry['path']] = entry['sha256']
    for repository in catalogue['sources']:
        for name in ('LICENSE', 'NOTICE', 'THIRD_PARTY_NOTICES.md'):
            path = Path(repository['id']) / name
            if name == 'LICENSE' or (source/path).exists():
                entries.setdefault(path, None)
    for relative, expected in entries.items():
        original = source/relative
        if relative.is_absolute() or '..' in relative.parts or original.resolve() != original:
            raise ValueError('invalid_skill_source_path')
        output = destination/relative
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, output)
        if expected and hashlib.sha256(output.read_bytes()).hexdigest() != expected:
            raise ValueError('skill_source_integrity_changed')
    return len(catalogue['skills'])


def install(target):
    if target.is_symlink():
        raise ValueError('destination_is_symlink')
    target = target.resolve()
    for component in COMPONENTS:
        if target.is_relative_to(PROJECT / component):
            raise ValueError('destination_inside_source_component')

    source = Path(os.environ.get('SEALEAP_SOURCE_ROOT', PROJECT/'.local/sealeap-sources')).resolve()
    if ('SEALEAP_SOURCE_ROOT' in os.environ or source.exists()) and not source.is_dir():
        raise ValueError('skill_source_directory_missing')
    if target.is_relative_to(source):
        raise ValueError('destination_inside_skill_sources')
    ignore = shutil.ignore_patterns('.*', '__pycache__', '*.pyc', 'node_modules')
    with new_directory(target) as stage:
        for component in COMPONENTS:
            shutil.copytree(PROJECT / component, stage / component, ignore=ignore)
        skills = install_skill_sources(stage, source) if source.is_dir() else 0
        # Check imports and both inline pages from the staged code, independently
        # of the calling shell's PYTHONPATH or the running development service.
        subprocess.run(
            [sys.executable, '-I', '-B', '-c',
             "import sys; sys.path.insert(0, 'commerce'); import server; "
             "server.page(); server.setup_page()"],
            cwd=stage, check=True,
        )
    return {'status': 'installed', 'offline_skill_packages': skills, 'checked': ['server_import', 'workbench_page', 'setup_page']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', type=Path, help='New application directory in an existing parent')
    os.umask(0o077)
    try:
        print(json.dumps(install(parser.parse_args().target)))
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f'Installation failed: {exc}\n')
