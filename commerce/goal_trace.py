"""Read-only goal-to-step-to-task-to-attempt-to-artifact trace."""
from datetime import datetime
import hashlib
import json
import math
import re


def definitions(schema, string):
    return [
        (
            'commerce_goal_trace_get',
            '按原商品计划汇总目标、步骤依赖、关联任务、执行尝试与产物引用；只读，不执行或恢复任务',
            schema({'case_id': string}, ['case_id']),
        )
    ]


def canonical(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(',', ':'),
        allow_nan=False,
    )


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def clean(value, limit=160):
    if not isinstance(value, str):
        return None
    value = ''.join(
        ' ' if ord(character) < 32 or ord(character) == 127 else character
        for character in value
    )
    value = ' '.join(value.split())
    return value[:limit] or None


def moment(value):
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            return parsed.timestamp() if parsed.tzinfo else None
        except (ValueError, OverflowError):
            return None
    return (
        value
        if type(value) in (int, float)
        and math.isfinite(value)
        and abs(value) <= 8640000000000
        else None
    )


def references(value, target, depth=0):
    if depth > 8:
        return False
    if isinstance(value, str):
        return value == target
    if isinstance(value, dict):
        return any(references(item, target, depth + 1) for item in value.values())
    if isinstance(value, list):
        return any(references(item, target, depth + 1) for item in value)
    return False


class GoalTrace:
    def __init__(self, service):
        self.service = service
        self.core = service.core

    def _artifact_index(self, db, case_id):
        rows = db.execute(
            'SELECT id,kind,payload,sha,created FROM org_artifacts '
            "WHERE case_id=? AND kind!='workflow_plan_version' "
            'ORDER BY created DESC,id DESC LIMIT 1000',
            (case_id,),
        ).fetchall()
        artifacts = []
        for ident, kind, raw, sha, created in rows:
            try:
                payload = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                payload = None
            artifacts.append(
                {
                    'id': ident,
                    'kind': clean(kind, 80),
                    'sha256': sha if isinstance(sha, str) else None,
                    'created_at': moment(created),
                    'payload': payload,
                    'intact': payload is not None
                    and hashlib.sha256(canonical(payload).encode()).hexdigest() == sha,
                }
            )
        return artifacts

    @staticmethod
    def _artifact(item):
        return {
            'id': item['id'],
            'kind': item['kind'],
            'sha256': item['sha256'],
            'created_at': item['created_at'],
            'intact': item['intact'],
        }

    def get(self, case_id):
        if not isinstance(case_id, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,160}', case_id):
            raise ValueError('trace_invalid_case')
        plan = self.service.workflow_plans.get(case_id)
        task_ids = {task['id'] for task in plan['tasks']}
        step_tasks = {
            step['task_id']
            for step in plan['payload']['steps']
            if step.get('task_id')
        }
        if not step_tasks <= task_ids:
            raise ValueError('trace_task_outside_plan')
        with self.core.db() as db:
            case_row = db.execute(
                'SELECT scope FROM org_cases WHERE id=?', (case_id,)
            ).fetchone()
            if not case_row:
                raise ValueError('trace_case_not_found')
            try:
                case_scope = json.loads(case_row[0])
            except (TypeError, json.JSONDecodeError):
                case_scope = {}
            artifacts = self._artifact_index(db, case_id)
            task_rows = {
                row[0]: row
                for row in db.execute(
                    'SELECT id,payload,status FROM tasks WHERE id IN ('
                    + ','.join('?' for _ in task_ids)
                    + ')',
                    tuple(sorted(task_ids)),
                )
            } if task_ids else {}
        edges = plan['payload']['graph']['edges']
        steps = []
        all_run_ids = set()
        artifact_links = {}
        for artifact in artifacts:
            for task_id in task_ids:
                if references(artifact['payload'], task_id):
                    artifact_links.setdefault(task_id, []).append(artifact)
        for step in plan['payload']['steps']:
            parents = [
                edge['from']
                for edge in edges
                if edge['to'] == step['id']
            ]
            task_id = step.get('task_id')
            unresolved = []
            if parents:
                parent_steps = {
                    item['id']: item for item in plan['payload']['steps']
                }
                missing = [ident for ident in parents if ident not in parent_steps]
                if missing:
                    unresolved.append('missing_predecessor_reference')
            if not task_id:
                unresolved.append('task_unlinked')
            row = task_rows.get(task_id) if task_id else None
            task = None
            runs = []
            local_attempts = []
            host_attempts = []
            step_artifacts = []
            if task_id:
                if row is None:
                    unresolved.append('task_not_found')
                else:
                    try:
                        payload = json.loads(row[1])
                        data = payload.get('input', {})
                    except (TypeError, json.JSONDecodeError):
                        payload = {}
                        data = {}
                    task = {
                        'id': task_id,
                        'kind': clean(payload.get('kind'), 40) or 'task',
                        'title': clean(
                            data.get('title') if isinstance(data, dict) else None,
                            160,
                        ) or '任务',
                        'status': clean(row[2], 64) or 'unknown',
                    }
                    with self.core.db() as db:
                        local = db.execute(
                            'SELECT operation,requested,started,finished,error,attempt '
                            'FROM task_runs WHERE task_id=?',
                            (task_id,),
                        ).fetchone()
                        if local:
                            local_attempts.append(
                                {
                                    'operation': clean(local[0], 40),
                                    'requested_at': moment(local[1]),
                                    'started_at': moment(local[2]),
                                    'finished_at': moment(local[3]),
                                    'status': 'failed'
                                    if local[4]
                                    else 'completed'
                                    if local[3] is not None
                                    else 'unknown',
                                    'attempt': local[5],
                                    'error': clean(local[4], 160),
                                }
                            )
                        linked_runs = {
                            item[0]
                            for item in db.execute(
                                'SELECT run_id FROM agent_actions WHERE task_id=?',
                                (task_id,),
                            )
                        }
                        linked_runs.update(
                            item[0]
                            for item in db.execute(
                                'SELECT run_id FROM market_research_runs WHERE task_id=?',
                                (task_id,),
                            )
                        )
                        for run_id in sorted(linked_runs):
                            run = db.execute(
                                'SELECT status,created,updated FROM agent_runs WHERE id=?',
                                (run_id,),
                            ).fetchone()
                            runs.append(
                                {
                                    'id': run_id,
                                    'status': clean(run[0], 64) if run else 'unknown',
                                    'created_at': moment(run[1]) if run else None,
                                    'updated_at': moment(run[2]) if run else None,
                                }
                            )
                        host_attempts.extend(
                            {
                                'id': ident,
                                'run_id': run_id,
                                'phase': clean(phase, 40),
                                'generation': generation,
                                'host': clean(host, 40),
                                'status': clean(status, 64),
                                'created_at': moment(created),
                                'updated_at': moment(updated),
                            }
                            for ident, run_id, phase, generation, host, status, created, updated in db.execute(
                                'SELECT id,run_id,phase,generation,host_id,status,created,updated '
                                'FROM agent_host_attempts WHERE task_id=? '
                                'ORDER BY created,id LIMIT 100',
                                (task_id,),
                            )
                        )
                        research = db.execute(
                            'SELECT document FROM market_research_jobs WHERE task_id=?',
                            (task_id,),
                        ).fetchone()
                        if research:
                            try:
                                document = json.loads(research[0])
                            except (TypeError, json.JSONDecodeError):
                                document = {}
                            candidate_ids = {
                                candidate.get('artifact_id')
                                for candidate in document.get('candidates', [])
                                if isinstance(candidate, dict)
                                and isinstance(candidate.get('artifact_id'), str)
                            }
                            for artifact in artifacts:
                                if artifact['id'] in candidate_ids:
                                    artifact_links.setdefault(task_id, []).append(artifact)
                    step_artifacts = list(
                        {
                            item['id']: item
                            for item in artifact_links.get(task_id, [])
                        }.values()
                    )
                    step_artifacts.sort(
                        key=lambda item: (
                            item['created_at'] is None,
                            -(item['created_at'] or 0),
                            item['id'],
                        )
                    )
                all_run_ids.update(run['id'] for run in runs)
            if task and task['status'] in ('failed', 'interrupted', 'unknown', 'partial'):
                unresolved.append('task_needs_attention')
            if task and task['status'] in ('queued', 'running'):
                unresolved.append('task_not_terminal')
            if any(item['status'] in ('failed', 'unknown', 'interrupted') for item in host_attempts):
                unresolved.append('host_attempt_needs_attention')
            steps.append(
                {
                    'id': step['id'],
                    'title': clean(step['title'], 160),
                    'predecessors': parents,
                    'task': task,
                    'local_attempts': local_attempts,
                    'runs': runs,
                    'host_attempts': host_attempts,
                    'artifacts': [
                        self._artifact(item)
                        for item in step_artifacts[:100]
                    ],
                    'unresolved': sorted(set(unresolved)),
                }
            )
        linked = sum(step['task'] is not None for step in steps)
        result = {
            'schema': 'commerce-goal-trace-v1',
            'case_id': case_id,
            'case_name': plan['name'],
            'demo': case_scope.get('synthetic') is True,
            'goal': clean(plan['payload']['goal'], 2000),
            'plan_revision': plan['revision'],
            'plan_source_sha256': plan['source_sha256'],
            'plan_stale': plan['stale'],
            'steps': steps,
            'summary': {
                'steps': len(steps),
                'linked_steps': linked,
                'unlinked_steps': len(steps) - linked,
                'runs': len(all_run_ids),
                'artifacts': sum(len(step['artifacts']) for step in steps),
                'unresolved_steps': sum(bool(step['unresolved']) for step in steps),
            },
            'unscoped_artifacts': len(artifacts) - len(
                {
                    item['id']
                    for values in artifact_links.values()
                    for item in values
                }
            ),
            'read_only': True,
            'actions_enabled': False,
            'external_execution_allowed': False,
        }
        result['trace_sha256'] = digest(result)
        return result

    def invoke(self, name, args):
        if name != 'commerce_goal_trace_get':
            raise ValueError('unknown_tool')
        return self.get(**args)
