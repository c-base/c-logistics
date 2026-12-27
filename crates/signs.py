"""Signs in the design of the 40C3: what the page /signs/ offers and what it starts with.

The sheet itself is set by the browser (static/crates/sign.css and sign.js) and printed
from there; this module only knows the choices and cleans the values from the address.
The logos, fonts and design elements come from the styleguide of the congress, see
static/crates/40c3/README.txt.
"""
import re
from pathlib import Path

ASSET_DIR = Path(__file__).resolve().parent / 'static' / 'crates' / '40c3'

# sRGB palette of the styleguide: 0, A and B are the key colours.
PALETTE = {
    '0': '#75B54B', '1': '#13AEA3', '2': '#999FCD', '3': '#B78FBF', '4': '#EB5D9D', '5': '#EB6F83',
    '6': '#F28931', '7': '#FAB93E', '8': '#7EAE83', '9': '#3B5831', '10': '#B69D93', '11': '#584744',
    'A': '#DFEED5', 'B': '#031202',
}

# scheme -> (name, paper, ink, colour of the logo that goes with it)
SCHEMES = {
    'white': ('Dunkel auf Weiss (Laserdrucker)', '#FFFFFF', PALETTE['B'], 'B'),
    'light': ('Dunkel auf Hell (A)', PALETTE['A'], PALETTE['B'], 'B'),
    'green': ('Dunkel auf Grün (0)', PALETTE['0'], PALETTE['B'], 'B'),
    'dark': ('Hell auf Dunkel (B)', PALETTE['B'], PALETTE['A'], 'A'),
}
FORMATS = {'landscape': 'A4 quer', 'portrait': 'A4 hoch'}
LOGOS = {'logo': 'Logo', 'logotext': 'Logo mit „MODEL_CITIZENS“', 'none': 'ohne Logo'}
# file names of the styleguide: 40C3_Logo_B.svg, 40C3_LogoText_B.svg
LOGO_FILES = {'logo': '40C3_Logo_', 'logotext': '40C3_LogoText_'}
LOGO_COLORS = {'auto': 'passend zum Schild', **{key: f'Farbe {key} ({color})' for key, color in PALETTE.items()}}
POSITIONS = {
    'br': 'unten rechts', 'bc': 'unten mittig', 'bl': 'unten links',
    'tr': 'oben rechts', 'tc': 'oben mittig', 'tl': 'oben links',
}
TEXT_FONTS = {'jersey': 'Jersey 10', 'hack': 'Hack', 'hack-bold': 'Hack Bold'}

# Sizes as in the template the signs follow (A4 landscape, 180 pt over 72 pt);
# longer lines shrink until they fit.
HEAD_PT, TEXT_PT = 180, 72
MIN_PT, MAX_PT = 12, 400
MAX_CHARS = 600
EXAMPLE = {'h': 'Gaffer-Bar', 't': 'Do not use on walls!\nNicht an die Wände kleben!'}

DECO_FOLDERS = {'icons': 'Icons', 'citizens': 'Citizens', 'boxes': 'Boxes', 'patterns': 'Patterns'}


def _deco():
    """The design elements by folder: [(title, [(key, name, one colour only?), …]), …]"""
    groups = []
    for folder, title in DECO_FOLDERS.items():
        entries = []
        for file in sorted((ASSET_DIR / folder).glob('*.svg'), key=lambda file: file.name.lower()):
            name = re.sub(r'^(Icon|Box|Pattern)_?', '', file.stem).replace('_', ' ')
            colors = set(re.findall(r'(?:fill|stroke):\s*(#[0-9a-f]+)', file.read_text(encoding='utf-8').lower()))
            entries.append((f'{folder}/{file.name}', name, len(colors) <= 1))
        groups.append((title, entries))
    return groups


DECO = _deco()
DECO_KEYS = {key for _, entries in DECO for key, _, _ in entries}


def _choice(value, choices, default):
    return value if value in choices else default


def _points(value, default):
    try:
        return min(max(int(value), MIN_PT), MAX_PT)
    except (TypeError, ValueError):
        return default


def _text(value):
    lines = [line.rstrip() for line in value.replace('\r\n', '\n').replace('\r', '\n')[:MAX_CHARS].split('\n')]
    return '\n'.join(lines).strip('\n')


def sign_from(params):
    """The sign described by the parameters of the address; without any, the example."""
    if 'h' not in params and 't' not in params:
        params = {**EXAMPLE, **{key: params[key] for key in params}}
    return {
        'head': _text(params.get('h', '')),
        'text': _text(params.get('t', '')),
        'format': _choice(params.get('f'), FORMATS, 'landscape'),
        'scheme': _choice(params.get('s'), SCHEMES, 'white'),
        'logo': _choice(params.get('l'), LOGOS, 'logo'),
        'logo_color': _choice(params.get('lc'), LOGO_COLORS, 'auto'),
        'position': _choice(params.get('p'), POSITIONS, 'br'),
        'deco': _choice(params.get('d'), DECO_KEYS, ''),
        'frame': params.get('b') == '1',
        'head_pt': _points(params.get('hs'), HEAD_PT),
        'text_pt': _points(params.get('ts'), TEXT_PT),
        'text_font': _choice(params.get('tf'), TEXT_FONTS, 'jersey'),
    }


def sign_context(params):
    """Everything the page needs: the sign and the choices of its form."""
    return {
        'sign': sign_from(params),
        'formats': FORMATS.items(),
        'schemes': [(key, name) for key, (name, _, _, _) in SCHEMES.items()],
        'logos': LOGOS.items(),
        'logo_colors': LOGO_COLORS.items(),
        'positions': POSITIONS.items(),
        'text_fonts': TEXT_FONTS.items(),
        'deco': DECO,
        'min_pt': MIN_PT, 'max_pt': MAX_PT, 'max_chars': MAX_CHARS,
        # for sign.js: colours of the schemes and the names of the logo files
        'sign_config': {
            'schemes': {key: {'paper': paper, 'ink': ink, 'logo': logo} for key, (_, paper, ink, logo) in SCHEMES.items()},
            'logoFiles': LOGO_FILES,
        },
    }
