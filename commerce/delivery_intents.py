"""Durable recovery for one open local delivery-review request per work item."""
import json

from research import canonical, digest


def request_fingerprint(request):
    keys = ('expected_package_sha256','expected_source_sha256','expected_review_sha256','checks','decision','confirmed')
    return digest(canonical([request[key] for key in keys]))


class DeliveryIntents:
    def __init__(self, core):
        with core.db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS delivery_review_intents (
                case_id TEXT NOT NULL, request_key TEXT NOT NULL, request_sha TEXT,
                request_json TEXT, state TEXT NOT NULL, PRIMARY KEY (case_id, request_key)
            )''')
            db.execute('''CREATE UNIQUE INDEX IF NOT EXISTS delivery_review_open_intent
                          ON delivery_review_intents(case_id) WHERE state='open' ''')

    @staticmethod
    def pending(db, case_id):
        row = db.execute("SELECT request_json,request_sha,request_key FROM delivery_review_intents WHERE case_id=? AND state='open'",
                         (case_id,)).fetchone()
        if not row:
            return None
        request = json.loads(row[0])
        if request['case_id'] != case_id or request['idempotency_key'] != row[2] or request_fingerprint(request) != row[1] or request['recoverable'] is not True:
            raise ValueError('workspace_delivery_operation_integrity')
        return request

    @staticmethod
    def _row(db, case_id, key):
        return db.execute('SELECT request_sha,state FROM delivery_review_intents WHERE case_id=? AND request_key=?',
                          (case_id, key)).fetchone()

    def guard(self, db, case_id, key, request_sha, *, required=False):
        row = self._row(db, case_id, key)
        if row:
            if row[1] != 'open':
                raise ValueError('workspace_delivery_operation_closed')
            if row[0] != request_sha:
                raise ValueError('organization_idempotency_conflict')
        elif self.pending(db, case_id):
            raise ValueError('workspace_delivery_operation_busy')
        elif required:
            raise ValueError('workspace_delivery_operation_not_staged')
        return bool(row)

    @staticmethod
    def open(db, request, request_sha):
        db.execute("INSERT INTO delivery_review_intents VALUES (?,?,?,?, 'open')",
                   (request['case_id'], request['idempotency_key'], request_sha, canonical(request)))

    def close(self, db, case_id, key, resolution, *, saved):
        row = self._row(db, case_id, key)
        state = 'acknowledged' if resolution == 'acknowledge' else 'discarded'
        if row and row[1] == state:
            return state
        if resolution == 'acknowledge' and not saved:
            raise ValueError('workspace_delivery_operation_not_saved')
        if resolution == 'discard_unsaved' and saved:
            raise ValueError('workspace_delivery_operation_already_saved')
        if row:
            if row[1] != 'open':
                raise ValueError('workspace_delivery_operation_closed')
            db.execute('UPDATE delivery_review_intents SET state=?,request_json=NULL WHERE case_id=? AND request_key=?',
                       (state, case_id, key))
        elif state == 'discarded':
            if self.pending(db, case_id):
                raise ValueError('workspace_delivery_operation_busy')
            # Fence a request that was lost before its first transaction reached the server.
            db.execute("INSERT INTO delivery_review_intents VALUES (?,?,NULL,NULL,'discarded')", (case_id, key))
        return state
