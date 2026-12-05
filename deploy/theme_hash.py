#!/usr/bin/env python3
"""Fingerprint of the c-base theme, so the build of the container notices an outdated one.

The theme is a git submodule. A `git pull` without `git submodule update --init`
leaves it on the old commit, and inside the image there is no git to tell. So the
fingerprint of the commit this repository expects is kept in deploy/theme.sha256:

    python deploy/theme_hash.py           print the fingerprint of the checked-out theme
    python deploy/theme_hash.py --check   exit with an error unless it is the recorded one
    python deploy/theme_hash.py --write   record it (after moving the submodule to a new commit)
"""
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
THEME = ROOT / 'static' / 'c-base-bootstrap'
RECORD = Path(__file__).resolve().parent / 'theme.sha256'
# what STATICFILES_DIRS in config/settings.py publishes
PARTS = ('css', 'js', 'fonts', 'img')


def theme_hash():
    """Hash over names and contents of the published theme files; None if the folder is empty."""
    files = sorted(path for part in PARTS for path in (THEME / part).rglob('*') if path.is_file())
    if not files:
        return None
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.relative_to(THEME).as_posix().encode() + b'\0')
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def recorded_hash():
    return RECORD.read_text().strip()


def main(arguments):
    found = theme_hash()
    if '--write' in arguments:
        if not found:
            sys.exit('static/c-base-bootstrap is empty - run: git submodule update --init')
        RECORD.write_text(found + '\n')
    elif '--check' in arguments:
        if not found:
            sys.exit('static/c-base-bootstrap is empty - run: git submodule update --init')
        if found != recorded_hash():
            sys.exit('static/c-base-bootstrap is not the theme this version expects (outdated?) - '
                     'run: git submodule update --init')
    else:
        print(found)


if __name__ == '__main__':
    main(sys.argv[1:])
