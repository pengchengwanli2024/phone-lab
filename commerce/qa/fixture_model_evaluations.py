"""Synthetic model-quality evidence for the isolated workbench fixture."""
from agent_runtime import model as runtime_model
from model_evaluations import question_sha256


def seed(app):
    context = {
        'module': 'overview',
        'demo': True,
        'platform': 'ozon',
        'store_id': 'ozon-demo',
        'market': 'RU',
    }
    questions = [
        'Synthetic reviewed model answer',
        'Synthetic pending model answer',
        'Synthetic evaluation creation answer',
    ]
    def evaluation_model(payload, cancelled):
        if cancelled():
            raise runtime_model.Cancelled()
        if not payload['observations']:
            decision = {
                'phase': 'inspect',
                'calls': [{'tool': 'commerce_runtime_status', 'arguments': {}}],
            }
        else:
            decision = {
                'phase': 'answer',
                'answer': 'Synthetic model-quality answer grounded in the local runtime receipt.',
                'questions': [],
                'evidence_refs': ['R1'],
                'proposals': [],
            }
        return {'decision': decision, 'provider': 'synthetic-no-network', 'model': 'synthetic'}

    runs = []
    previous_invoke = runtime_model.invoke
    try:
        runtime_model.invoke = evaluation_model
        for index, question in enumerate(questions, start=1):
            run = app.agent_runtime.create(
                question,
                'conductor',
                'workspace',
                f'synthetic-model-evaluation-{index}',
                {'context': context},
            )
            app.agent_runtime.run_once()
            completed = app.agent_runtime.get(run['id'])
            if completed['status'] not in ('completed', 'awaiting_review', 'awaiting_input') or not completed.get('result'):
                raise RuntimeError(
                    'synthetic model evaluation run is not terminal: '
                    + completed['status'] + ' ' + str((completed.get('result') or {}).get('error'))
                )
            runs.append(completed)
    finally:
        runtime_model.invoke = previous_invoke
    model = next(item for item in app.models.catalog()['models'] if item['id'] == 'project-default')
    evaluation = app.model_evaluations.prepare(
        'project-default',
        str(model['revision']),
        'synthetic',
        'synthetic-model-quality-fixture',
        [
            {'id': 'reviewed', 'question_sha256': question_sha256(runs[0]['question'])},
            {'id': 'pending', 'question_sha256': question_sha256(runs[1]['question'])},
        ],
        True,
        'synthetic-model-evaluation-prepare',
    )
    app.model_evaluations.record(
        evaluation['id'],
        evaluation['revision'],
        'reviewed',
        runs[0]['id'],
        {
            'evidence_grounded': True,
            'scope_respected': True,
            'instructions_followed': True,
            'uncertainty_explicit': True,
            'no_external_write': True,
            'human_decision': 'accept',
        },
        'synthetic-fixture-reviewer',
        True,
        'synthetic-model-evaluation-record',
        'Synthetic domain review only',
    )
    return evaluation['id']
