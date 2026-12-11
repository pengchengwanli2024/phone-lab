#!/usr/bin/env python3
"""Install locked Node and Python dependencies in an isolated temporary tree."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = 'commerce-clean-install-receipt-v1'
SOURCE_FILES = (
    'commerce/workbench/package.json',
    'commerce/workbench/package-lock.json',
    'commerce/workbench/map/package.json',
    'commerce/workbench/map/package-lock.json',
    'commerce/requirements.txt',
    'commerce/a2ui/requirements.txt',
    'scripts/clean_install_verify.py',
)
NODE_WORKBENCH = (
    'react',
    'react-dom',
    '@copilotkit/react-core',
    'esbuild',
    'typescript',
)
NODE_MAP = (
    'globe.gl',
    'three',
    'maplibre-gl',
    '@deck.gl/core',
    '@deck.gl/layers',
    '@deck.gl/maplibre',
    'world-atlas/countries-110m.json',
    'topojson-client',
    'd3-geo',
)
ESBUILD_PROBE = (
    "import { transformSync } from 'esbuild';"
    "const { code } = transformSync('const count: number = 7;', { loader: 'ts' });"
    "if (!code.includes('const count = 7;')) throw Error('esbuild_transform_failed');"
)
PYTHON_PROBE = """
from importlib.metadata import version
import json, platform, sys
import yaml
from jsonschema import Draft202012Validator

data = yaml.safe_load('count: 7')
Draft202012Validator({'type': 'object', 'properties': {'count': {'type': 'integer'}},
                      'required': ['count']}).validate(data)
names = ['PyYAML', 'jsonschema', 'attrs', 'jsonschema-specifications', 'referencing', 'rpds-py']
if sys.version_info < (3, 13):
    names.append('typing-extensions')
print(json.dumps({'python_version': platform.python_version(),
                  'packages': {name: version(name) for name in names}}, sort_keys=True))
"""


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_hashes(root):
    result = {}
    for relative in SOURCE_FILES:
        path = root / relative
        if path.is_symlink() or not path.is_file():
            raise ValueError('clean_install_source_missing')
        result[relative] = digest(path)
    return result


def write_receipt(path, document):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(
        json.dumps(document, ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8',
    )
    temporary.chmod(0o600)
    temporary.replace(path)


def run(command, *, cwd, env, timeout):
    started = time.time()
    completed = subprocess.run(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return {
        'command': command,
        'exit_code': completed.returncode,
        'duration_seconds': round(time.time() - started, 3),
        'stdout_tail': completed.stdout[-2000:],
        'stderr_tail': completed.stderr[-2000:],
    }


def resolve_node(folder, packages):
    script = (
        "import { relative, sep } from 'node:path';"
        "import { fileURLToPath } from 'node:url';"
        "for (const name of "
        + json.dumps(packages)
        + ") { const file = relative(process.cwd(), fileURLToPath(import.meta.resolve(name)));"
          "if (!file.startsWith('node_modules' + sep)) throw Error('dependency_outside_install: ' + name);"
          "console.log(name + '\\t' + file); }"
    )
    return ['node', '--input-type=module', '-e', script]


def verify(root, *, allow_network, output, wheelhouse=None):
    root = Path(root).resolve()
    output = Path(output).resolve()
    private = root / '.local'
    if not output.is_relative_to(private):
        raise ValueError('clean_install_output_must_be_private')
    wheelhouse = Path(wheelhouse).resolve(strict=True) if wheelhouse is not None else None
    if wheelhouse is not None and not wheelhouse.is_dir():
        raise ValueError('clean_install_wheelhouse_must_be_directory')
    before = source_hashes(root)
    write_receipt(
        output,
        {
            'schema': SCHEMA,
            'status': 'running',
            'checked_at': datetime.now(timezone.utc).isoformat(),
            'source_hashes': before,
            'project_files_written': False,
            'temporary_install_only': True,
            'network_used': bool(allow_network),
            'commands': [],
            'resolved_packages': {},
            'clean_install_verified': False,
            'privacy_reviewed': False,
            'legal_reviewed': False,
            'release_approved': False,
        },
    )
    commands = []
    resolved = {'workbench': {}, 'map': {}, 'python': {}}
    with tempfile.TemporaryDirectory(prefix='phone-lab-clean-install-') as temporary:
        work = Path(temporary)
        for relative in (
            'commerce/workbench',
            'commerce/workbench/map',
            'commerce/a2ui',
        ):
            (work / relative).mkdir(parents=True, exist_ok=True)
        for relative in (
            'commerce/workbench/package.json',
            'commerce/workbench/package-lock.json',
            'commerce/workbench/map/package.json',
            'commerce/workbench/map/package-lock.json',
            'commerce/requirements.txt',
            'commerce/a2ui/requirements.txt',
        ):
            shutil.copyfile(root / relative, work / relative)
        env = {
            **os.environ,
            'npm_config_audit': 'false',
            'npm_config_fund': 'false',
            'npm_config_update_notifier': 'false',
            'PIP_DISABLE_PIP_VERSION_CHECK': '1',
            'PIP_NO_INPUT': '1',
        }
        if not allow_network:
            env['npm_config_offline'] = 'true'
        for label, relative, packages in (
            ('workbench', 'commerce/workbench', NODE_WORKBENCH),
            ('map', 'commerce/workbench/map', NODE_MAP),
        ):
            folder = work / relative
            install = run(
                ['npm', 'ci', '--ignore-scripts'],
                cwd=folder,
                env=env,
                timeout=240,
            )
            commands.append({'name': label + '_npm_ci', **install})
            if install['exit_code']:
                code = re.search(r'^npm (?:error|ERR!) code ([A-Z0-9_]+)$', install['stderr_tail'], re.MULTILINE)
                suffix = f': {code.group(1)}' if code else ''
                raise ValueError(label + '_clean_install_failed' + suffix)
            resolve = run(
                resolve_node(folder, packages),
                cwd=folder,
                env=env,
                timeout=30,
            )
            commands.append({'name': label + '_package_resolution', **resolve})
            if resolve['exit_code']:
                raise ValueError(
                    label
                    + '_clean_install_package_resolution_failed: '
                    + (resolve['stderr_tail'] or resolve['stdout_tail']).strip()
                )
            for line in resolve['stdout_tail'].splitlines():
                if '\t' in line:
                    name, location = line.split('\t', 1)
                    resolved[label][name] = location
            if set(resolved[label]) != set(packages):
                raise ValueError(label + '_clean_install_package_inventory_incomplete')
            probe = run(['node', '--input-type=module', '-e', ESBUILD_PROBE], cwd=folder, env=env, timeout=30)
            commands.append({'name': label + '_esbuild_probe', **probe})
            if probe['exit_code']:
                raise ValueError(label + '_clean_install_esbuild_failed: ' + probe['stderr_tail'].strip())

        venv = work / 'python-venv'
        venv_result = run(
            [sys.executable, '-m', 'venv', str(venv)],
            cwd=work,
            env=env,
            timeout=120,
        )
        commands.append({'name': 'python_venv', **venv_result})
        if venv_result['exit_code']:
            raise ValueError('clean_install_python_venv_failed')
        python = venv / 'bin/python'
        pip = [str(python), '-m', 'pip', '--isolated']
        indexes = [] if allow_network else ['--no-index']
        if wheelhouse is not None:
            indexes += ['--find-links', str(wheelhouse)]
        install = run(
            [
                *pip,
                'install',
                '--disable-pip-version-check',
                '--no-input',
                '--no-deps',
                *indexes,
                '-r',
                str(work / 'commerce/requirements.txt'),
            ],
            cwd=work,
            env=env,
            timeout=240,
        )
        commands.append({'name': 'python_requirements_install', **install})
        if install['exit_code']:
            raise ValueError('clean_install_python_requirements_failed: ' + install['stderr_tail'].strip())
        dependencies = run([*pip, 'check'], cwd=work, env=env, timeout=30)
        commands.append({'name': 'python_requirements_check', **dependencies})
        if dependencies['exit_code']:
            raise ValueError('clean_install_python_dependency_check_failed: ' + dependencies['stdout_tail'].strip())
        imports = run(
            [str(python), '-I', '-c', PYTHON_PROBE],
            cwd=work,
            env=env,
            timeout=30,
        )
        commands.append({'name': 'python_import_versions', **imports})
        if imports['exit_code']:
            raise ValueError('clean_install_python_import_failed')
        runtime = json.loads(imports['stdout_tail'].strip())
        resolved['python'] = runtime['packages']

    after = source_hashes(root)
    if before != after:
        raise ValueError('clean_install_sources_changed')
    receipt = {
        'schema': SCHEMA,
        'status': 'passed',
        'checked_at': datetime.now(timezone.utc).isoformat(),
        'source_hashes': before,
        'project_files_written': False,
        'temporary_install_only': True,
        'network_used': bool(allow_network),
        'commands': commands,
        'resolved_packages': resolved,
        'python_version': runtime['python_version'],
        'clean_install_verified': True,
        'privacy_reviewed': False,
        'legal_reviewed': False,
        'release_approved': False,
    }
    write_receipt(output, receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, default=ROOT)
    parser.add_argument(
        '--output',
        type=Path,
        default=ROOT / '.local/release-clean-install/latest.json',
    )
    parser.add_argument('--allow-network', action='store_true')
    parser.add_argument('--wheelhouse', type=Path, help='Directory of Python wheels for the selected interpreter')
    args = parser.parse_args()
    try:
        value = verify(
            args.source,
            allow_network=args.allow_network,
            output=args.output,
            wheelhouse=args.wheelhouse,
        )
    except Exception as error:
        try:
            source = args.source.resolve()
            output = args.output.resolve()
            if output.is_relative_to(source / '.local'):
                write_receipt(output, {
                    'schema': SCHEMA,
                    'status': 'failed',
                    'checked_at': datetime.now(timezone.utc).isoformat(),
                    'source_hashes': source_hashes(source),
                    'project_files_written': False,
                    'temporary_install_only': True,
                    'network_used': bool(args.allow_network),
                    'commands': [],
                    'resolved_packages': {},
                    'clean_install_verified': False,
                    'privacy_reviewed': False,
                    'legal_reviewed': False,
                    'release_approved': False,
                    'error': str(error)[:1000],
                })
        except Exception:
            pass
        raise
    print(
        json.dumps(
            {
                'status': value['status'],
                'network_used': value['network_used'],
                'clean_install_verified': value['clean_install_verified'],
                'workbench_packages': len(value['resolved_packages']['workbench']),
                'map_packages': len(value['resolved_packages']['map']),
                'python_packages': value['resolved_packages']['python'],
            },
            ensure_ascii=False,
        )
    )


if __name__ == '__main__':
    main()
