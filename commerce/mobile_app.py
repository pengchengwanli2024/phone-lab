"""Static PWA shell for the local-only mobile pairing preview."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent / 'web/mobile'


def page():
    html = (ROOT / 'index.html').read_text()
    return html.replace(
        '/* INLINE_CSS */', (ROOT / 'mobile.css').read_text()
    ).replace('/* INLINE_JS */', (ROOT / 'mobile.js').read_text())


def offline_page():
    return page().replace(
        '<title>移动控制 · Phone-Lab</title>',
        '<title>离线 · 移动控制 · Phone-Lab</title>',
    )


def manifest():
    return (ROOT / 'manifest.webmanifest').read_text()


def service_worker():
    return (ROOT / 'sw.js').read_text()


def icon():
    return (ROOT / 'icon.svg').read_text()
