#!/usr/bin/env python3
"""Reject runtime artifacts and recognizable secrets; never print matched values."""
import argparse
import ipaddress
import re
import subprocess
from pathlib import Path

BLOCKED_PARTS = {'.git-local', '.local', '.venv', 'memory', 'data', 'backups',
                 'pre-change-backups', 'displays-backups', 'reviews', '.claude', '.codex', '.agents', '.tools', '.esphome'}
BLOCKED_NAMES = {'.mcp.json', 'boat_facts.json', 'boat-chat.env', 'boatstack.env', 'token.pass',
                 'secrets.yaml', 'control-panel-auth.json', 'auth.json', 'displays.json', 'displays.secrets.json', 'displays-backups', 'last-flash.json'}
BLOCKED_SUFFIX_NAMES = ('.db-wal', '.db-shm', '.sqlite-wal', '.sqlite-shm', '.sqlite3-wal', '.sqlite3-shm',
                        '.env.bak', '.env.orig', '.env~')  # SQLite sidecars and settings backups: Path.suffix misses them
BLOCKED_PREFIXES = (('displays', 'build'), ('build', 'displays'))
BLOCKED_SUFFIXES = {'.sqlite', '.sqlite3', '.db', '.jsonl', '.log', '.secret', '.tar', '.gz', '.zip',
                    '.bin', '.elf', '.uf2'}
SECRET_PATTERNS = [
    re.compile(rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'),
    re.compile(rb'\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b'),
    re.compile(rb'\bAKIA[A-Z0-9]{16}\b'),
    re.compile(rb'\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{30,}\b'),
    re.compile(rb'https?://[^\s/:]+:[^\s/@]+@'),
    re.compile(rb'(?m)^\s*key:\s*["\']?[A-Za-z0-9+/]{43}=["\']?\s*$'),  # ESPHome API encryption key
]
YAML_SECRET_PATTERNS = [
    re.compile(rb'(?m)^\s*(?:password|ota_password|ap_password):\s*(?!!secret)\S'),
]

# Vessel identifiers (AGENTS.md forbids committing MMSIs and positions). Heuristic and conservative: a
# nine-digit number counts only on a line that names an MMSI, and a coordinate only as the value of a
# latitude/longitude/position key with four or more decimals. Allow-lists, all reviewed by hand:
#   - ALLOWED_MMSI / ALLOWED_ADDRESSES / ALLOWED_COORDINATES: exact placeholder values the tree documents.
#   - ALLOW_MARKER: put it on a line (in a comment or a string) to exempt that one line from these rules.
ALLOW_MARKER = b'public-tree: allow'
ALLOWED_MMSI = {b'123456789', b'987654321', b'999000111'}
ALLOWED_ADDRESSES = {'100.64.0.1'}  # documentation-style Tailscale address used by tests/test-remote.sh
ALLOWED_COORDINATES = set()
MMSI_LINE = re.compile(rb'(?i)mmsi[^\n]{0,40}?(?<![\d.])(\d{9})(?![\d.]*\d)')
POSITION_VALUE = re.compile(rb'(?i)\b(?:lat(?:itude)?|lon(?:g|gitude)?|lng|position)\w*["\']?\s*[:=]\s*["\']?\[?\s*(-?\d{1,3}\.\d{4,})')


def mmsi_literal_is_placeholder(value):
    return (value in ALLOWED_MMSI or len(set(value)) == 1 or value.startswith(b'00000') or value == b'123456789')


def vessel_identifier_findings(data):
    problems = []
    for line in data.splitlines():
        if ALLOW_MARKER in line:
            continue
        if 'vessel MMSI' not in problems and any(not mmsi_literal_is_placeholder(m) for m in MMSI_LINE.findall(line)):
            problems.append('vessel MMSI')
        if 'vessel position' not in problems:
            for value in POSITION_VALUE.findall(line):
                if value.decode() not in ALLOWED_COORDINATES and set(value.lstrip(b'-')) - set(b'0.'):
                    problems.append('vessel position'); break
    return problems


def findings(name, data):
    path = Path(name)
    if set(path.parts) & BLOCKED_PARTS or path.name in BLOCKED_NAMES:
        return ['runtime/private artifact']
    if any(path.parts[i:i + len(p)] == p for p in BLOCKED_PREFIXES for i in range(len(path.parts))) or path.suffix in BLOCKED_SUFFIXES or path.name.endswith(BLOCKED_SUFFIX_NAMES) or path.name.startswith('vesselstack.env.') or (path.name.endswith('.env') and not path.name.endswith('example.env')):
        return ['runtime/private artifact']
    problems = []
    patterns = SECRET_PATTERNS + (YAML_SECRET_PATTERNS if path.name.endswith(('.yaml', '.yml', '.yaml.in')) else [])
    if any(pattern.search(data) for pattern in patterns):problems.append('credential pattern')
    for value in re.findall(rb'(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])', data):
        try:
            ip = ipaddress.ip_address(value.decode())
            if str(ip) not in ALLOWED_ADDRESSES and any(ip in network for network in PRIVATE_NETWORKS):problems.append('private network literal');break
        except ValueError:pass
    if re.search(rb'(?i)\b(?:[a-f0-9]{2}:){5}[a-f0-9]{2}\b',data):
        if any(value.lower()!=b'00:00:00:00:00:00' for value in re.findall(rb'(?i)\b(?:[a-f0-9]{2}:){5}[a-f0-9]{2}\b',data)):
            problems.append('hardware address')
    return problems + vessel_identifier_findings(data)


PRIVATE_NETWORKS = [ipaddress.ip_network((address, prefix)) for address, prefix in (
    (0x0A000000, 8), (0xAC100000, 12), (0xC0A80000, 16), (0x64400000, 10))]  # RFC 1918 and the shared (CGNAT/Tailscale) range, a /10 starting at 100.64


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory',type=Path)
    parser.add_argument('--staged',action='store_true')
    args=parser.parse_args()
    failures=[];count=0
    if args.directory:
        entries=((str(p.relative_to(args.directory)),p.read_bytes()) for p in args.directory.rglob('*')
                 if p.is_file() and '.git' not in p.relative_to(args.directory).parts and '__pycache__' not in p.parts)
    else:
        names=subprocess.check_output(['git','-c',f'safe.directory={Path.cwd()}','ls-files','-z']).decode().split('\0')
        def read(name):
            return subprocess.check_output(['git','-c',f'safe.directory={Path.cwd()}','show',':'+name]) if args.staged else Path(name).read_bytes()
        entries=((name,read(name)) for name in names if name)
    for name,data in entries:
        count+=1
        for reason in findings(name,data):failures.append((name,reason))
    for name,reason in failures:print(f'{name}: {reason}')
    if failures:raise SystemExit(f'Public-tree check failed: {len(failures)} finding(s), values withheld')
    print(f'Public-tree check passed: {count} files (heuristic scan; manual review still required)')


if __name__=='__main__':main()
