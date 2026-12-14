#!/usr/bin/env python3
"""Shared literal bookmark picker for LF and bm-route."""
import argparse
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys

VARIABLE = re.compile(r'\$\{([A-Za-z_]\w*)(?::-(.*))?\}(/.*)?|\$([A-Za-z_]\w*)(/.*)?', re.ASCII)


def resolve_path(raw, env):
    """Resolve literal absolute paths and the HOME/XDG forms used by voidrice."""
    if raw.startswith(('"', "'")):
        values = shlex.split(raw, comments=True)
        if len(values) != 1:
            raise ValueError('Expected one quoted path')
        raw = values[0]
    else:
        raw = re.split(r'\s+#', raw, maxsplit=1)[0].rstrip()
    if raw == '~' or raw.startswith('~/'):
        raw = env['HOME'] + raw[1:]
    elif match := VARIABLE.fullmatch(raw):
        braced, fallback, rest, simple, suffix = match.groups()
        key = braced or simple
        if key not in ('HOME', 'ZDOTDIR') and not key.startswith('XDG_'):
            raise ValueError(f'Unsupported bookmark variable {key}')
        value = env.get(key)
        if not value and fallback is not None:
            value = resolve_path(fallback, env)
        if not value:
            raise ValueError(f'Bookmark variable {key} is unset')
        raw = value + (rest or suffix or '')
    if not raw.startswith('/') or any(ord(char) < 32 or ord(char) == 127 for char in raw):
        raise ValueError('Expected an absolute, single-line bookmark path')
    return raw


def read_bookmarks(source, env, *, strict=False):
    return parse_bookmarks(source.read_text(errors='surrogateescape'), source.name, env, strict=strict)


def parse_bookmarks(text, name, env, *, strict=False):
    entries = []
    errors = []
    for number, line in enumerate(text.split('\n'), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        try:
            label, raw = line.split(maxsplit=1)
            if any(ord(c) < 32 or ord(c) == 127 for c in label):
                raise ValueError('Invalid bookmark label')
            entries.append((label, resolve_path(raw, env)))
        except ValueError as error:
            errors.append(f'{name}:{number}: {error}')
    if strict and errors:
        raise ValueError('\n'.join(errors))
    for error in errors:
        print(error, file=sys.stderr)
    if not entries:
        raise ValueError('No usable directory bookmarks')
    return entries


def choose(entries, action, *, graphical=False):
    # The picker identifies a displayed record. A returned string never becomes
    # a command or a new filesystem path.
    rows = {os.fsencode(f'{index}  {label}  {path}'):path
            for index, (label, path) in enumerate(entries, 1)}
    if graphical:
        if shutil.which('rofi'):
            command = ['rofi', '-dmenu', '-i', '-no-custom', '-p', f'{action} to where?']
        else:
            command = ['dmenu', '-l', '20', '-i', '-p', f'{action} to where?']
        separator = b'\n'
    else:
        command = ['fzf', '--read0', '--print0', '--no-multi', '--delimiter=  ', '--preview', 'ls -A -- {3..}',
                   '--layout=reverse', '--height=40%', '--prompt', f'{action} to where? ']
        separator = b'\0'
    result = subprocess.run(command, input=separator.join(rows)+separator,
                            stdout=subprocess.PIPE, check=False)
    if result.returncode in (1, 130):
        return None
    result.check_returncode()
    row = result.stdout.removesuffix(separator)
    if row not in rows:
        raise ValueError('Picker returned an unknown bookmark')
    destination = rows[row]
    if not Path(destination).is_dir():
        raise ValueError(f'Bookmark is not a directory: {destination}')
    return destination


def jump(destination, client):
    if not re.fullmatch('[0-9]+', client):
        raise ValueError('Jump requires an LF client ID')
    # LF's double-quoted lexer accepts literal semicolons and whitespace, and
    # decodes escaped backslashes and quotes. This is LF argv, not shell text.
    quoted = destination.replace('\\', '\\\\').replace('"', '\\"')
    subprocess.run(['lf', '-remote', f'send {client} cd "{quoted}"'], check=True, timeout=5)


def selection(options, env):
    if options.graphical:
        files = [os.fsdecode(line) for line in sys.stdin.buffer.read().split(b'\n') if line]
        if any(not os.path.lexists(name) for name in files):
            raise ValueError('nsxiv supplied an ambiguous or unavailable selection')
        return files
    if not options.lf_selection:
        return options.files
    if env.get('fs'):
        files = env['fs'].split('\n')  # Corresponds to the reviewed LF filesep.
        if any(not name.startswith('/') or not os.path.lexists(name) for name in files):
            raise ValueError('LF supplied an ambiguous or unavailable selection')
        return files
    return [env['f']] if env.get('f') else []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['jump', 'copy', 'move'])
    parser.add_argument('files', nargs='*')
    parser.add_argument('--lf-selection', action='store_true')
    parser.add_argument('--confirm', action='store_true')
    parser.add_argument('--graphical', action='store_true', help='Select an nsxiv destination with rofi and read line-delimited files')
    options = parser.parse_intermixed_args()
    env = os.environ
    try:
        files = selection(options, env)
        if options.action != 'jump' and not files:
            return 0
        config = Path(env.get('XDG_CONFIG_HOME') or Path.home()/'.config')
        target = choose(read_bookmarks(config/'zsh/bm-dirs', {**env, 'ZDOTDIR':str(config/'zsh')}), options.action.capitalize(),
                        graphical=options.graphical)
        if target is None:
            return 0
        if options.action == 'jump':
            jump(target, env.get('id', ''))
            return 0
        if options.confirm:
            print('From:')
            for path in files:
                print(f'  {path!r}')
            print(f'To: {target}')
            if input(f'{options.action.capitalize()}? [y/N] ').strip().lower() != 'y':
                return 0
        operation = ['mv', '-iv'] if options.action == 'move' else ['cp', '-ivr']
        if options.graphical:
            operation = ['mv', '--update=none-fail'] if options.action == 'move' else ['cp', '-r', '--update=none-fail']
        subprocess.run([*operation, '--target-directory='+target, '--', *files], check=True)
        try:
            subprocess.run(['notify-send', f'{options.action.capitalize()} complete', f'Sent to {target}'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return 0
    except (EOFError, KeyboardInterrupt):
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'Bookmark action stopped: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
