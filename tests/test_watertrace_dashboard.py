"""Markup and CSS contracts; these do not substitute for browser visual QA."""
from html.parser import HTMLParser
from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[1] / 'watertrace/static'


class Elements(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.elements = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))


def test_all_dashboard_bindings_resolve_to_unique_elements():
    html = (ROOT / 'index.html').read_text()
    elements = Elements(html).elements
    ids = [attrs['id'] for _, attrs in elements if 'id' in attrs]
    assert len(ids) == len(set(ids))
    bindings = set(re.findall(r"\$\('([^']+)'\)", (ROOT / 'app.js').read_text()))
    assert bindings <= set(ids)
    assert sum(tag == 'main' for tag, _ in elements) == 1
    assert any(tag == 'a' and attrs.get('href') == '#main-content' for tag, attrs in elements)
    for tag, attrs in elements:
        if tag == 'dialog':
            assert attrs.get('aria-labelledby') in ids


def test_radar_geometry_and_range_control_are_not_squeezed_by_generic_input_rules():
    css = (ROOT / 'style.css').read_text()
    assert 'href="/static/base.css"' in (ROOT / 'index.html').read_text()
    assert re.search(r'\.map-stack #satellite\s*\{[^}]*height:auto', css)
    assert re.search(r'#comparison-position\s*\{[^}]*width:clamp\(100px', css)
    assert not re.search(r'\.map-toolbar input\s*\{', css)
    assert 'prefers-reduced-motion:reduce' in (ROOT / 'base.css').read_text()
    assert '[hidden] { display:none!important; }' in (ROOT / 'base.css').read_text()
    assert '@import' not in css


def test_dashboard_exposes_all_six_change_categories():
    html = (ROOT / 'index.html').read_text()
    elements = Elements(html).elements
    classes = {attrs.get('class') for tag, attrs in elements if tag == 'i'}
    assert {'new-swatch', 'repeat-swatch', 'absent-swatch', 'baseline-swatch',
            'no-water-swatch', 'unassessed-swatch'} <= classes
    slider = next(attrs for _, attrs in elements if attrs.get('id') == 'comparison-position')
    assert slider['type'] == 'range' and slider['min'] == '0' and slider['max'] == '100'
    assert slider['aria-label']


def test_markup_does_not_require_unsafe_inline_content_security_policy():
    elements = Elements((ROOT / 'index.html').read_text()).elements
    for tag, attrs in elements:
        assert 'style' not in attrs
        assert not any(name.startswith('on') for name in attrs)
        if tag == 'script':
            assert attrs.get('src', '').startswith('/static/')
    css = (ROOT / 'style.css').read_text()
    assert re.search(r'#comparison-earlier\s*\{[^}]*pointer-events:none', css)


def test_guided_workspace_has_empty_state_and_progressive_technical_controls():
    elements = Elements((ROOT / 'index.html').read_text()).elements
    attrs_by_id = {attrs['id']: attrs for _, attrs in elements if 'id' in attrs}
    assert 'hidden' in attrs_by_id['analysis-content']
    assert 'hidden' not in attrs_by_id['getting-started']
    assert attrs_by_id['zone-detail']['tabindex'] == '-1'
    assert 'next-zone' in attrs_by_id and 'result-explanation' in attrs_by_id
    advanced = [attrs for tag, attrs in elements if tag == 'details' and
                ('advanced-tools' in attrs.get('class', '') or 'technical-details' in attrs.get('class', ''))]
    assert len(advanced) == 3
    assert all('open' not in attrs for attrs in advanced)


def test_map_first_layout_uses_matching_reading_order_and_keeps_guidance_visible():
    html = (ROOT / 'index.html').read_text()
    assert html.index('class="metrics"') < html.index('class="workspace"')
    assert html.index('id="map-frame"') < html.index('id="zone-list"') < html.index('id="zone-detail"')
    assert html.index('id="zone-detail"') < html.index('id="result-guide"')
    guide = next(attrs for _, attrs in Elements(html).elements if attrs.get('id') == 'result-guide')
    assert 'hidden' not in guide
    css = (ROOT / 'style.css').read_text()
    assert '.getting-started :focus-visible { outline-color:var(--accent); }' in css
    assert '#examples { grid-template-columns:1fr; }' in css
    assert not re.search(r'(?<![\w-])order\s*:', css)  # Keep visual and keyboard order aligned.


def test_choosing_a_zone_shows_its_review_form_beside_the_map():
    html = (ROOT / 'index.html').read_text()
    panel = html[html.index('<aside class="review-panel"'):]
    panel = panel[:panel.index('</aside>')]
    assert all(f'id="{name}"' in panel for name in ('zone-list', 'next-zone', 'zone-detail', 'review-outcome', 'save-review'))


def test_no_text_is_smaller_than_twelve_pixels():
    css = (ROOT / 'style.css').read_text()
    sizes = [float(size) for size in re.findall(r'(?:font-size|font):[^;}]*?(\d+(?:\.\d+)?)px', css)]
    assert len(sizes) > 50 and min(sizes) >= 12


def test_zone_bars_fill_the_width_of_their_card():
    script = (ROOT / 'app.js').read_text()
    bar = script[script.index("const bar=svgElement('svg'"):]
    assert "preserveAspectRatio:'none'" in bar[:bar.index(');')]


def test_the_radar_page_links_back_to_every_dashboard_section():
    html = (ROOT / 'index.html').read_text()
    assert all(f'href="{address}"' in html for address in ('/', '/#accuracy', '/#help'))


def test_the_phone_menu_style_reaches_only_the_top_bar():
    """The list of example images is a nav too; it must not become a floating menu."""
    css = re.sub(r'/\*.*?\*/', '', (ROOT / 'base.css').read_text(), flags=re.S)
    assert not re.search(r'(?<!header )\bnav\b[^{},]*\{', css)


@pytest.mark.parametrize('foreground', ['ink', 'soft', 'mute', 'faint', 'water', 'visit', 'call'])
@pytest.mark.parametrize('background', ['ground', 'panel', 'raised'])
def test_radar_page_text_has_readable_contrast(foreground, background):
    css = (ROOT / 'base.css').read_text() + (ROOT / 'style.css').read_text()
    colours = dict(re.findall(r'--(\w+):#([0-9a-f]{6})', css))
    foreground, background = colours[foreground], colours[background]
    def luminance(hex_color):
        components = [int(hex_color[i:i+2], 16) / 255 for i in (0, 2, 4)]
        linear = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in components]
        return sum(c * weight for c, weight in zip(linear, (.2126, .7152, .0722)))
    light, dark = sorted([luminance(foreground), luminance(background)], reverse=True)
    assert (light + .05) / (dark + .05) >= 4.5
