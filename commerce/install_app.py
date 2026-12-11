"""Install the local commerce application into a new directory."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from state_migration import new_directory

PROJECT = Path(__file__).resolve().parents[1]
COMPONENTS = ('commerce', 'crawlers', 'docs', 'scripts', 'monitor', 'creative', '.agents/skills')


def install(target):
    if target.is_symlink():
        raise ValueError('destination_is_symlink')
    target = target.resolve()
    for component in COMPONENTS:
        if target.is_relative_to(PROJECT / component):
            raise ValueError('destination_inside_source_component')

    ignore = shutil.ignore_patterns('.*', '__pycache__', '*.pyc', 'node_modules')
    with new_directory(target) as stage:
        for component in COMPONENTS:
            shutil.copytree(PROJECT / component, stage / component, ignore=ignore)
        # Check imports and both inline pages from the staged code, independently
        # of the calling shell's PYTHONPATH or the running development service.
        subprocess.run(
            [sys.executable, '-I', '-B', '-c',
             "import sys; sys.path.insert(0, 'commerce'); import server; "
             "server.page(); server.setup_page()"],
            cwd=stage, check=True,
        )
    return {'status': 'installed', 'offline_skill_packages': 0, 'checked': ['server_import', 'workbench_page', 'setup_page']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', type=Path, help='New application directory in an existing parent')
    os.umask(0o077)
    try:
        print(json.dumps(install(parser.parse_args().target)))
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f'Installation failed: {exc}\n')
