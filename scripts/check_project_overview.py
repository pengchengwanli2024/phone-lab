#!/usr/bin/env python3
"""Validate the five project overview documents and their local references."""
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
OVERVIEW = ROOT / 'docs/project-overview'
FILES = (
    'README.md',
    '产品需求规格说明书.md',
    '技术架构与实现说明书.md',
    '工作台设计与交互规范.md',
    '业务开发与验收指南.md',
    '经营业务流程与岗位操作手册.md',
)
DIAGRAMS = ('functions.svg', 'architecture.svg', 'business-flow.svg')
REQUIREMENTS = {
    *(f'B{index:02}' for index in range(1, 13)),
    *(f'A{index:02}' for index in range(1, 9)),
    *(f'U{index:02}' for index in range(1, 9)),
    *(f'X{index:02}' for index in range(1, 9)),
    *(f'O{index:02}' for index in range(1, 7)),
}
TASKS = {f'T{index:02}' for index in range(1, 15)}


def local_links(path):
    values = re.findall(r'\]\(([^)]+)\)', path.read_text(encoding='utf-8'))
    return [
        value
        for value in values
        if not re.match(r'^[a-z]+:', value, re.I)
        and not value.startswith('#')
    ]


def check(root=ROOT):
    root = Path(root)
    overview = root / 'docs/project-overview'
    errors = []
    missing_files = [
        name for name in FILES if not (overview / name).is_file()
    ]
    missing_diagrams = [
        name for name in DIAGRAMS if not (overview / name).is_file()
    ]
    if missing_files:
        errors.append({'code': 'overview_missing_files', 'items': missing_files})
    if missing_diagrams:
        errors.append(
            {'code': 'overview_missing_diagrams', 'items': missing_diagrams}
        )
    if missing_files:
        return {
            'schema': 'commerce-project-overview-check-v1',
            'status': 'failed',
            'files': len(FILES) - len(missing_files),
            'requirements': 0,
            'tasks': 0,
            'links': 0,
            'errors': errors,
        }

    product = overview / '产品需求规格说明书.md'
    product_text = product.read_text(encoding='utf-8')
    requirement_ids = re.findall(
        r'^\*\*([BAUXO]\d\d)',
        product_text,
        flags=re.M,
    )
    duplicate_requirements = sorted(
        {value for value in requirement_ids if requirement_ids.count(value) > 1}
    )
    missing_requirements = sorted(REQUIREMENTS - set(requirement_ids))
    extra_requirements = sorted(set(requirement_ids) - REQUIREMENTS)
    if duplicate_requirements:
        errors.append(
            {
                'code': 'overview_duplicate_requirements',
                'items': duplicate_requirements,
            }
        )
    if missing_requirements or extra_requirements:
        errors.append(
            {
                'code': 'overview_requirement_set_mismatch',
                'missing': missing_requirements,
                'extra': extra_requirements,
            }
        )

    requirement_blocks = re.split(
        r'(?=^\*\*[BAUXO]\d\d)',
        product_text,
        flags=re.M,
    )
    without_links = []
    for block in requirement_blocks:
        matched = re.match(r'\*\*([BAUXO]\d\d)', block)
        if matched and not local_links_from_text(block):
            without_links.append(matched.group(1))
    if without_links:
        errors.append(
            {
                'code': 'overview_requirement_without_local_evidence',
                'items': without_links,
            }
        )

    development = overview / '业务开发与验收指南.md'
    development_text = development.read_text(encoding='utf-8')
    task_ids = re.findall(r'^\| (T\d\d)', development_text, flags=re.M)
    missing_tasks = sorted(TASKS - set(task_ids))
    extra_tasks = sorted(set(task_ids) - TASKS)
    if len(task_ids) != len(set(task_ids)):
        errors.append(
            {
                'code': 'overview_duplicate_tasks',
                'items': sorted(
                    {value for value in task_ids if task_ids.count(value) > 1}
                ),
            }
        )
    if missing_tasks or extra_tasks:
        errors.append(
            {
                'code': 'overview_task_set_mismatch',
                'missing': missing_tasks,
                'extra': extra_tasks,
            }
        )

    link_count = 0
    broken = []
    for name in FILES:
        source = overview / name
        for link in local_links(source):
            target = link.split('#', 1)[0]
            link_count += 1
            # The mutable multi-session coordination log is intentionally absent
            # from isolated verification snapshots. A real checkout still has it
            # and this exception does not apply there.
            if (
                target == '../../commerce/WORK_COORDINATION.md'
                and not (root / 'commerce/WORK_COORDINATION.md').exists()
            ):
                continue
            if not (source.parent / target).exists():
                broken.append({'file': name, 'link': link})
    if broken:
        errors.append({'code': 'overview_broken_links', 'items': broken})

    readme = (overview / 'README.md').read_text(encoding='utf-8')
    main_documents_missing = [
        name
        for name in FILES[1:]
        if f']({name})' not in readme
    ]
    if main_documents_missing:
        errors.append(
            {
                'code': 'overview_readme_missing_documents',
                'items': main_documents_missing,
            }
        )

    return {
        'schema': 'commerce-project-overview-check-v1',
        'status': 'failed' if errors else 'passed',
        'files': len(FILES),
        'requirements': len(requirement_ids),
        'tasks': len(task_ids),
        'links': link_count,
        'diagrams': len(DIAGRAMS),
        'errors': errors,
    }


def local_links_from_text(value):
    links = re.findall(r'\]\(([^)]+)\)', value)
    return [
        link
        for link in links
        if not re.match(r'^[a-z]+:', link, re.I)
        and not link.startswith('#')
    ]


def main():
    result = check()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
