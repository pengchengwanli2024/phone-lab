"""Assert the project's existing locked Python runtime, without installing."""
import importlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import sys


def locked_packages(root, python_version):
    packages = {}
    for filename in ('commerce/requirements.txt', 'commerce/a2ui/requirements.txt'):
        for line in (root / filename).read_text().splitlines():
            line = line.strip()
            if not line or line.startswith(('#', '-r ')):
                continue
            pin, separator, marker = line.partition(';')
            if separator:
                upper = re.fullmatch(r'''python_version\s*<\s*(['"])(\d+)\.(\d+)\1''', marker.strip())
                if upper is None:
                    raise ValueError('unsupported lock marker in ' + filename)
                if python_version[:2] >= (int(upper[2]), int(upper[3])):
                    continue
            name, required = (part.strip() for part in pin.split('=='))
            actual = importlib.metadata.version(name)
            assert actual == required, name + ' locked dependency mismatch'
            packages[name] = actual
    return packages


def main():
    assert os.environ.get('VERIFY_NETWORK_GUARD_ACTIVE') == '1', 'Python fixture network guard required'
    assert sys.version_info >= (3, 12), 'Python 3.12 or newer required'
    packages = locked_packages(Path(__file__).resolve().parents[2], sys.version_info)
    for name in ('yaml', 'jsonschema', 'referencing', 'service'):
        importlib.import_module(name)
    print(json.dumps({'python': sys.version.split()[0], 'packages': packages, 'commerce_import': True}))


if __name__ == '__main__':
    main()
