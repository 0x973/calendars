import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from packaging.version import Version


PYPI_JSON_URL = 'https://pypi.org/pypi/chinesecalendar/json'


def read_pinned_version(requirements_file):
    for line in requirements_file.read_text(encoding='utf-8').splitlines():
        if line.startswith('chinesecalendar=='):
            return line.split('==', 1)[1]
    raise ValueError('requirements.txt missing chinesecalendar== pin')


def write_pinned_version(requirements_file, version):
    lines = requirements_file.read_text(encoding='utf-8').splitlines()
    updated = [
        f'chinesecalendar=={version}'
        if line.startswith('chinesecalendar==')
        else line
        for line in lines
    ]
    requirements_file.write_text('\n'.join(updated) + '\n', encoding='utf-8')


def get_latest_version():
    with urlopen(PYPI_JSON_URL, timeout=15) as response:
        payload = json.load(response)
    return payload['info']['version']


def supports_year(year, version):
    subprocess.run(
        [
            sys.executable,
            '-m',
            'pip',
            'install',
            '--disable-pip-version-check',
            '--quiet',
            '--upgrade',
            f'chinesecalendar=={version}',
        ],
        check=True,
    )
    from chinese_calendar.constants import holidays
    return any(value.year == year for value in holidays)


def write_output(output_file, values):
    lines = [f'{key}={value}' for key, value in values.items()]
    output_file.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--requirements', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()

    current = read_pinned_version(args.requirements)
    latest = get_latest_version()
    next_year = datetime.now(ZoneInfo('Asia/Shanghai')).year + 1
    if Version(latest) <= Version(current):
        write_output(args.output, {
            'updated': 'false',
            'ready': 'false',
            'next_year': str(next_year),
            'latest': latest,
            'reason': 'no_newer_version',
        })
        return
    if not supports_year(next_year, latest):
        write_output(args.output, {
            'updated': 'false',
            'ready': 'false',
            'next_year': str(next_year),
            'latest': latest,
            'reason': 'next_year_not_supported',
        })
        return
    write_pinned_version(args.requirements, latest)
    write_output(args.output, {
        'updated': 'true',
        'ready': 'true',
        'next_year': str(next_year),
        'latest': latest,
        'reason': 'ready',
    })


if __name__ == '__main__':
    main()
