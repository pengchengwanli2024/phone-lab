"""One React artifact for the browser and for opaque Harness iframes.

The page always carries its own style, shared kit and executable shell. Business
documents and deferred modules are fetched on demand by browsers from
/workspace/document/<id>, while a host that only receives an HTML string (the Harness
srcdoc iframe has no usable origin) keeps them inline as the default.
"""
from functools import lru_cache
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent

DOCUMENTS = ('legacy', 'product', 'intel-map')
MODULES = ('system-pages',)
_BLOCK = re.compile(
    r'<script id="commerce-embedded-(?P<id>[a-z][a-z0-9-]*)"(?P<module> data-commerce-module="1")? '
    r'type="application/octet-stream">(?P<payload>[^<]*)</script>'
)


def template_version():
    path = ROOT / 'web/workbench.html'
    stat = path.stat()
    return path, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@lru_cache(maxsize=1)
def browser_template(version):
    html = version[0].read_text()
    matches = list(_BLOCK.finditer(html))
    found = {match['id']: match['payload'] for match in matches}
    documents = {match['id'] for match in matches if not match['module']}
    modules = {match['id'] for match in matches if match['module']}
    if len(matches) != len(found) or documents != set(DOCUMENTS) or modules - set(MODULES) or not all(found.values()):
        raise RuntimeError('embedded_documents_incomplete')
    return without_documents(html), found


def payloads():
    return browser_template(template_version())[1].copy()


def without_documents(html):
    """Keep each block's completion marker so a module still initialises on its own."""
    def replace(match):
        return '<script id="commerce-embedded-%s" type="application/octet-stream" data-commerce-fetch="1"></script>' % match['id']
    return _BLOCK.sub(replace, html)


def page(documents=True):
    from ui.build import generated
    css = generated() + '\n' + (ROOT / 'ui/primitives.css').read_text() + '\n' + (ROOT / 'web/workbench.bundle.css').read_text()
    kit = (ROOT / 'ui/status.js').read_text() + '\n' + (ROOT / 'ui/kit.js').read_text() + '\n' + (ROOT / 'ui/shipping-files.js').read_text()
    template = (ROOT / 'web/workbench.html').read_text() if documents else browser_template(template_version())[0]
    return template.replace('/* INLINE_STYLE */', css).replace('/* INLINE_KIT */', kit).replace('/* INLINE_APP */', (ROOT / 'web/workbench.bundle.js').read_text())
