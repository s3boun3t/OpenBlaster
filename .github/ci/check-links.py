# SPDX-License-Identifier: GPL-2.0-only
"""Check relative links and heading anchors in the public Markdown documents."""
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit


def anchors(path):
    result = set()
    for heading in re.findall(r'^#{1,6}\s+(.+?)\s*#*$', path.read_text(), re.M):
        slug = re.sub(r'[^\w -]', '', heading.lower()).replace(' ', '-')
        unique = slug
        suffix = 1
        while unique in result:
            unique = f'{slug}-{suffix}'
            suffix += 1
        result.add(unique)
    return result


def main():
    errors = []
    for document in sorted(Path('.').glob('*.md')):
        for link in re.findall(r'\]\(([^\s)]+)\)', document.read_text()):
            url = urlsplit(link)
            if url.scheme or url.netloc:
                continue
            target = document.parent / unquote(url.path) if url.path else document
            if not target.exists():
                errors.append(f'{document}: missing {link}')
            elif url.fragment and target.suffix.lower() == '.md' and target.is_file():
                if unquote(url.fragment) not in anchors(target):
                    errors.append(f'{document}: missing heading {link}')
    if errors:
        raise SystemExit('\n'.join(errors))
    print('Public Markdown links and headings checked.')


if __name__ == '__main__':
    main()
