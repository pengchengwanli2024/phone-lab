"""Private synthetic Ozon-wizard browser fixture. No workers, model calls or store writes."""
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]
if not os.environ.get('COMMERCE_STATE') or not os.environ.get('COMMERCE_PORT'):
    raise SystemExit('Isolated state and port are required')
import server
from service import Commerce

app = Commerce(server.STATE)
server.Handler.secret = 'synthetic-ozon-wizard-browser-only'
(server.STATE / 'auth.token').write_text(server.Handler.secret)
server.Handler.service = app
(server.STATE / 'fixture.json').write_text(json.dumps({'synthetic': True}))
try:
    server.CommerceHTTPServer(('127.0.0.1', server.PORT), server.Handler).serve_forever()
finally:
    app.agent_runtime.stop()
