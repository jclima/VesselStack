#!/usr/bin/env python3
"""Strict, shell-free parser for VesselStack env files.

Standard library only, so it also works as ``python3 -I common/env_file.py``.

The grammar is the intersection of what bash ``source``, systemd
EnvironmentFile, Docker Compose and ``shlex.split(comments=True)`` read the
same way. Anything that any of them could expand, execute or read differently
is rejected, and an error never contains the value that caused it.

File: UTF-8, LF line endings, no NUL bytes.
Line: blank | ``# comment`` | ``[export ]KEY=VALUE`` [whitespace ``#comment``].
VALUE: adjacent segments with no unquoted whitespace between them:
  bare           A-Za-z0-9_@%+=:,./-
  'single'       literal, no single quote inside
  "double"       literal except the escapes \\" and \\\\
The last assignment of a key wins.

CLI (exit 0 ok, 1 grammar errors, 2 usage or I/O errors):
  check FILE | get FILE KEY... | dump0 FILE | canonical FILE
"""

import re
import sys

END_SENTINEL = "__VESSELSTACK_ENV_END__"

RESERVED_KEYS = frozenset({
    "PATH", "IFS", "PS4", "ENV", "BASH_ENV", "SHELLOPTS", "BASHOPTS",
    "LD_PRELOAD", "LD_LIBRARY_PATH", "PYTHONPATH",
})

_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_BARE = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_@%+=:,./-")
_META = frozenset(";&|<>()*?[]{}~!")
_WS = " \t"

HINTS = {
    "E_ENCODING": "save the file as UTF-8",
    "E_CR": "the file has Windows line endings (CR); convert it to Unix (LF) line endings",
    "E_NUL": "remove the NUL byte",
    "E_SYNTAX": "write the line as KEY=VALUE, a # comment, or leave it blank",
    "E_RESERVED_KEY": "this name is reserved and cannot be set here; remove the line",
    "E_EXPANSION": "put the value in single quotes, because $ and backticks are not allowed otherwise",
    "E_BACKSLASH": "inside double quotes only \\\" and \\\\ are allowed; use single quotes for other text",
    "E_HASH": "put the value in quotes, or put a space before the # comment",
    "E_SECOND_WORD": "put the whole value in quotes",
    "E_METACHAR": "put the value in single quotes",
    "E_BARE_CHAR": "put the value in single quotes",
    "E_UNBALANCED_QUOTE": "close the quote on the same line",
    "E_NOT_CANONICAL": "rewrite the line the way vesselstack writes it (KEY=value, 'value' or \"value\")",
    "E_UNWRITABLE": "this value cannot be written safely; change it",
}


class EnvFileError(Exception):
    """Raised by parse() with every problem found: ``errors`` is a list of
    (line_number, key_or_None, code, hint). Values are never included."""

    def __init__(self, errors):
        self.errors = list(errors)
        Exception.__init__(self, "; ".join(format_error(e) for e in self.errors))


def format_error(err):
    line, key, code, hint = err
    return "line %d: %s: %s: %s" % (line, key if key else "-", code, hint)


class Record(object):
    __slots__ = ("key", "value", "exported", "line")

    def __init__(self, key, value, exported, line):
        self.key, self.value, self.exported, self.line = key, value, exported, line

    def __iter__(self):
        return iter((self.key, self.value, self.exported, self.line))

    def __eq__(self, other):
        return tuple(self) == tuple(other)

    def __hash__(self):
        return hash(tuple(self))

    def __repr__(self):
        return "Record(key=%r, exported=%r, line=%d)" % (self.key, self.exported, self.line)


class _Bad(Exception):
    def __init__(self, code):
        Exception.__init__(self, code)
        self.code = code


def _parse_value(s, i):
    """Parse a value starting at s[i]; return the value. Raises _Bad."""
    n = len(s)
    out = []
    while i < n:
        c = s[i]
        if c in _WS:
            break
        if c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise _Bad("E_UNBALANCED_QUOTE")
            body = s[i + 1:j]
            if "\x00" in body:
                raise _Bad("E_NUL")
            out.append(body)
            i = j + 1
        elif c == '"':
            i += 1
            buf = []
            while True:
                if i >= n:
                    raise _Bad("E_UNBALANCED_QUOTE")
                d = s[i]
                if d == '"':
                    i += 1
                    break
                if d == "$" or d == "`":
                    raise _Bad("E_EXPANSION")
                if d == "\\":
                    if i + 1 < n and s[i + 1] in '"\\':
                        buf.append(s[i + 1])
                        i += 2
                        continue
                    raise _Bad("E_BACKSLASH")
                buf.append(d)
                i += 1
            out.append("".join(buf))
        elif c in _BARE:
            j = i
            while j < n and s[j] in _BARE:
                j += 1
            out.append(s[i:j])
            i = j
        elif c == "$" or c == "`":
            raise _Bad("E_EXPANSION")
        elif c == "\\":
            raise _Bad("E_BACKSLASH")
        elif c == "#":
            raise _Bad("E_HASH")
        elif c in _META:
            raise _Bad("E_METACHAR")
        else:
            raise _Bad("E_BARE_CHAR")
    # Rest of the line: whitespace, then nothing or a comment.
    rest = s[i:]
    if rest:
        stripped = rest.lstrip(_WS)
        if stripped and not stripped.startswith("#"):
            raise _Bad("E_SECOND_WORD")
    return "".join(out)


def _parse_line(raw):
    """Return None for blank/comment lines, else (key, value, exported)."""
    s = raw.lstrip(_WS)
    if not s or s.startswith("#"):
        return None
    exported = False
    if s.startswith("export") and len(s) > 6 and s[6] in _WS:
        exported = True
        s = s[6:].lstrip(_WS)
    eq = s.find("=")
    if eq <= 0 or not _KEY_RE.match(s[:eq]):
        raise _Bad("E_SYNTAX")
    key = s[:eq]
    if key in RESERVED_KEYS:
        raise _Bad("E_RESERVED_KEY")
    return key, _parse_value(s, eq + 1), exported


def parse_all(text):
    """Every assignment in order (duplicates kept). Raises EnvFileError."""
    if isinstance(text, (bytes, bytearray)):
        try:
            text = bytes(text).decode("utf-8")
        except UnicodeDecodeError:
            raise EnvFileError([(0, None, "E_ENCODING", HINTS["E_ENCODING"])])
    errors = []
    if "\x00" in text:
        errors.append((0, None, "E_NUL", HINTS["E_NUL"]))
    if "\r" in text:
        errors.append((0, None, "E_CR", HINTS["E_CR"]))
    if errors:
        raise EnvFileError(errors)
    records = []
    for number, raw in enumerate(text.split("\n"), 1):
        try:
            parsed = _parse_line(raw)
        except _Bad as bad:
            s = raw.lstrip(_WS)
            if s.startswith("export") and len(s) > 6 and s[6] in _WS:
                s = s[6:].lstrip(_WS)
            key = s.split("=", 1)[0] if "=" in s else None
            if key is not None and not _KEY_RE.match(key):
                key = None
            errors.append((number, key, bad.code, HINTS[bad.code]))
            continue
        if parsed is not None:
            records.append(Record(parsed[0], parsed[1], parsed[2], number))
    if errors:
        raise EnvFileError(errors)
    return records


def parse(text):
    """Winning assignment per key (last wins), ordered by its line number."""
    last = {}
    for rec in parse_all(text):
        last[rec.key] = rec
    return sorted(last.values(), key=lambda r: r.line)


def load(path):
    with open(path, "rb") as handle:
        return parse(handle.read())


def canonical_line(key, value):
    """Mirror install.sh env_line: bare when non-empty and only
    [A-Za-z0-9_@%+=:,./-]; else 'single-quoted' when there is no single quote;
    else "double-quoted" with no escaping. Values env_value_problem refuses
    (newline, CR, or a single quote together with \\ " $ `) raise ValueError."""
    if not _KEY_RE.match(key):
        raise ValueError("invalid key")
    if "\n" in value or "\r" in value or "\x00" in value:
        raise ValueError("multi-line value")
    if "'" in value and any(c in value for c in '\\"$`'):
        raise ValueError("unwritable value")
    if value and all(c in _BARE for c in value):
        return "%s=%s" % (key, value)
    if "'" not in value:
        return "%s='%s'" % (key, value)
    return '%s="%s"' % (key, value)


def _canonical_errors(data):
    text = data.decode("utf-8")
    errors = []
    for number, raw in enumerate(text.split("\n"), 1):
        try:
            parsed = _parse_line(raw)
        except _Bad:
            continue
        if parsed is None:
            continue
        key, value, _ = parsed
        try:
            ok = canonical_line(key, value) == raw
        except ValueError:
            ok = False
        if not ok:
            errors.append((number, key, "E_NOT_CANONICAL", HINTS["E_NOT_CANONICAL"]))
    return errors


def _usage():
    sys.stderr.write("usage: env_file.py check FILE | get FILE KEY... | dump0 FILE | canonical FILE\n")
    return 2


def main(argv):
    if len(argv) < 2:
        return _usage()
    cmd, args = argv[0], argv[1:]
    if cmd in ("check", "dump0", "canonical"):
        if len(args) != 1:
            return _usage()
    elif cmd == "get":
        if len(args) < 2:
            return _usage()
    else:
        return _usage()
    try:
        with open(args[0], "rb") as handle:
            data = handle.read()
    except OSError as exc:
        sys.stderr.write("cannot read %s: %s\n" % (args[0], exc.strerror or "error"))
        return 2
    try:
        records = parse(data)
        errors = _canonical_errors(data) if cmd == "canonical" else []
    except EnvFileError as exc:
        errors, records = exc.errors, None
    if errors:
        for err in errors:
            sys.stderr.write(format_error(err) + "\n")
        return 1
    if cmd == "get":
        values = dict((r.key, r.value) for r in records)
        out = "".join(values.get(k, "") + "\n" for k in args[1:])
        sys.stdout.buffer.write(out.encode("utf-8"))
        sys.stdout.buffer.flush()
    elif cmd == "dump0":
        chunks = []
        for r in records:
            chunks.append(("%s\0%s\0%s\0" % (r.key, r.value, "export" if r.exported else "-")).encode("utf-8"))
        chunks.append(("%s\0%d\0-\0" % (END_SENTINEL, len(records))).encode("utf-8"))
        sys.stdout.buffer.write(b"".join(chunks))
        sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
