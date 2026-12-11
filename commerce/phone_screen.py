"""Accessible text on an Android screen, read during an explicit control session.

Studied from OpenMausBot server/drivers/phone-proxy.ts (parseUiNodes,
readNodes and tap_text). Independent standard-library implementation.

Differences from that reference, each forced by this project's rules:

* System UI is dropped. The control indicator this project shows on the phone
  is a status-bar notification, and AGENTS.md forbids it entering OCR input or
  business data. Nodes owned by com.android.systemui (status bar, notification
  shade, navigation bar) and by the indicator package are never returned.
* Reading needs the same control lease as input. A read is not a passive
  preview here: it runs uiautomator on the device and returns what is on
  screen, so it is only allowed inside a session that already shows the
  indicator.
* Text matching never guesses. Zero matches, or several matches without an
  explicit index, is an error that lists the candidates rather than tapping one.
"""
import re
import xml.etree.ElementTree as ET

MAX_XML = 2 * 1024 * 1024
MAX_NODES = 250
MAX_TEXT = 200
EXCLUDED_PACKAGES = ('com.android.systemui', 'org.phonelab.indicator')
BOUNDS = re.compile(r'^\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]$')
CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
# Characters XML 1.0 forbids, raw or as numeric references. Some Android builds
# emit them inside labels; one bad label must not make the whole screen unreadable.
INVALID_XML = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]|&#(?:x0*(?:[0-8bBcCeE]|1[0-9a-fA-F])|0*(?:[0-8]|1[124-9]|2[0-9]|3[01]));')


def _clean(value):
    text = CONTROL.sub('', value or '').strip()
    return text[:MAX_TEXT]


def _document(raw):
    if isinstance(raw, bytes):
        raw = raw.decode('utf-8', 'replace')
    if not isinstance(raw, str):
        raise ValueError('phone_screen_invalid')
    if len(raw) > MAX_XML:
        raise ValueError('phone_screen_too_large')
    start = raw.find('<?xml')
    if start < 0:
        start = raw.find('<hierarchy')
    if start < 0:
        raise ValueError('phone_screen_unreadable')
    end = raw.rfind('</hierarchy>')
    if end < 0:
        raise ValueError('phone_screen_unreadable')
    return INVALID_XML.sub('', raw[start:end + len('</hierarchy>')])


def parse_nodes(raw, width=None, height=None):
    """Visible, labelled application nodes in screen order; system UI excluded."""
    document = _document(raw)
    if '<!DOCTYPE' in document or '<!ENTITY' in document:
        raise ValueError('phone_screen_unreadable')
    try:
        root = ET.fromstring(document)
    except ET.ParseError:
        raise ValueError('phone_screen_unreadable') from None
    nodes, excluded = [], 0
    for element in root.iter('node'):
        package = element.get('package') or ''
        if package in EXCLUDED_PACKAGES:
            excluded += 1
            continue
        match = BOUNDS.match(element.get('bounds') or '')
        if not match:
            continue
        x1, y1, x2, y2 = (int(v) for v in match.groups())
        if width is not None and height is not None:
            x1, x2 = max(0, min(x1, width)), max(0, min(x2, width))
            y1, y2 = max(0, min(y1, height)), max(0, min(y2, height))
        if x2 <= x1 or y2 <= y1:
            continue
        text, description = _clean(element.get('text')), _clean(element.get('content-desc'))
        resource = _clean(element.get('resource-id'))
        if not (text or description or resource):
            continue
        nodes.append({'index': len(nodes), 'text': text, 'description': description, 'resource_id': resource,
                      'class': _clean(element.get('class')), 'package': _clean(package),
                      'clickable': element.get('clickable') == 'true', 'enabled': element.get('enabled') != 'false',
                      'bounds': [x1, y1, x2, y2], 'center': [(x1 + x2) // 2, (y1 + y2) // 2]})
        if len(nodes) >= MAX_NODES:
            break
    return {'nodes': nodes, 'truncated': len(nodes) >= MAX_NODES, 'system_ui_excluded': excluded}


def _label(node):
    return ' · '.join(v for v in (node['text'], node['description']) if v)


def find(nodes, text, exact=False, index=None):
    """The one node to tap for a visible text, or a ValueError naming why not."""
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise ValueError('phone_text_target_invalid')
    if type(exact) is not bool or (index is not None and (type(index) is not int or index < 0)):
        raise ValueError('phone_text_target_invalid')
    wanted = text.strip().casefold()
    matches = []
    for node in nodes:
        values = [v.casefold() for v in (node['text'], node['description']) if v]
        if any(v == wanted if exact else wanted in v for v in values) and node['enabled']:
            matches.append(node)
    if not matches:
        raise ValueError('phone_text_not_found')
    if index is None:
        if len(matches) > 1:
            raise ValueError('phone_text_ambiguous')
        return matches[0]
    if index >= len(matches):
        raise ValueError('phone_text_not_found')
    return matches[index]


def candidates(nodes, text, limit=10):
    """Labels a caller can choose from after a not-found or ambiguous result."""
    wanted = (text or '').strip().casefold()
    rows = [n for n in nodes if wanted and any(wanted in v.casefold() for v in (n['text'], n['description']) if v)]
    return [{'index': i, 'label': _label(n), 'center': n['center']} for i, n in enumerate(rows[:limit])]
