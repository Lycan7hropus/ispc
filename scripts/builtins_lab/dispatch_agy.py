#!/usr/bin/env python3
# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Run an owned task through agy; process success is not task acceptance."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys

import run as runner


def workspace_identity(repo, owned_output=None):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(repo), *args])
    untracked = {}
    for raw in git('ls-files', '--others', '--exclude-standard', '-z').split(b'\0'):
        if not raw:
            continue
        name = os.fsdecode(raw)
        path = Path(repo) / name
        if owned_output is not None and path.absolute().is_relative_to(Path(owned_output).absolute()):
            continue
        if path.is_symlink():
            untracked[name] = hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
        elif path.is_file():
            untracked[name] = runner.sha256(path)
    return dict(head=git('rev-parse', 'HEAD').decode().strip(),
                status=git('status', '--porcelain=v1').decode(),
                untracked_sha256=untracked,
                tracked_diff_sha256=hashlib.sha256(git('diff', 'HEAD', '--binary')).hexdigest())


def backend_result(log):
    result = None
    for line in log.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue  # CLI diagnostic lines are retained verbatim alongside NDJSON.
        if isinstance(event, dict) and event.get('event') == 'result':
            result = event.get('result')
    return result if isinstance(result, dict) else None


def quota_signal(log):
    """Return retry details when the backend refused the turn for an exhausted quota."""
    for line in log.splitlines():
        if not line.startswith('AGY_ERROR:'):
            continue
        try:
            error = json.loads(line.removeprefix('AGY_ERROR:'))
        except json.JSONDecodeError:
            continue
        if not isinstance(error, dict) or (error.get('status') != 'RESOURCE_EXHAUSTED'
                                           and error.get('error_code') != 429):
            continue
        reset = re.search(r'Resets in (?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?', str(error.get('short_error', '')))
        seconds = None
        if reset and any(reset.groups()):
            hours, minutes, secs = (int(part or 0) for part in reset.groups())
            seconds = hours * 3600 + minutes * 60 + secs
        return dict(retry_after_seconds=seconds, error_id=error.get('error_id'))
    return None


def dispatch(task, repo, output, timeout=360, expected=(), *, effort=None, model=None, on_start=None, evidence=None,
             context_dirs=(), json_schema=None):
    if timeout < 30:
        raise ValueError('timeout must be at least 30 seconds')
    executable = shutil.which('agy') or shutil.which('agy', path=str(Path.home() / '.local/bin'))
    if executable is None:
        raise ValueError('agy not found in PATH')
    task_text = Path(task).read_text()
    if not task_text.strip():
        raise ValueError('task is empty')
    if any(Path(name).is_absolute() or '..' in Path(name).parts for name in expected):
        raise ValueError('expected artifacts must be relative to the owned output')
    repo = Path(repo).resolve()
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    host_output = output if evidence is None else Path(evidence).resolve()
    if evidence is not None:
        if host_output.is_relative_to(output):
            raise ValueError('dispatch evidence must be outside agent-writable output')
        host_output.mkdir(parents=True, exist_ok=False)
    task_copy = host_output / 'task.txt'
    task_copy.write_text(task_text)
    command = [executable, '--sandbox', '--mode', 'accept-edits',
               '--print-timeout', str(timeout - 10) + 's',
               '--output-format', 'stream-json', '--print', task_text]
    if json_schema is None:
        command[4:4] = ['--add-dir', str(repo)]
    else:
        if len(expected) != 1 or context_dirs:
            raise ValueError('structured response must own one artifact and use inline context')
        command[1:1] = ['--json-schema', str(Path(json_schema).resolve(strict=True))]
    for directory in context_dirs:
        directory = Path(directory).resolve(strict=True)
        if not directory.is_dir():
            raise ValueError('agent context must be a directory')
        command[1:1] = ['--add-dir', str(directory)]
    if model is not None:
        command[1:1] = ['--model', model]
    if effort is not None:
        if effort not in {"low", "medium", "high", "xhigh", "max"}:
            raise ValueError("unknown agy effort")
        command[1:1] = ["--effort", effort]
    before = workspace_identity(repo, output)
    report = dict(status='running', backend='agy', cwd=str(output),
                  executable=executable, executable_sha256=runner.sha256(Path(executable)),
                  task_sha256=runner.sha256(task_copy),
                  argv=command[:-1] + ['<contents of retained task.txt>'],
                  workspace_before=before,
                  expected_artifacts=list(expected),
                  remote_timeout_limitation='CLI timeout does not establish remote-turn cancellation; do not automatically resubmit partial tasks.',
                  limitation='Sandbox and task instructions do not prove completion or correctness; review retained artifacts.')

    def save():
        path = host_output / 'dispatch.json'
        if evidence is None:
            path.write_text(json.dumps(report, indent=2) + '\n')
        else:
            draft = path.with_suffix('.tmp')
            draft.write_text(json.dumps(report, indent=2) + '\n')
            draft.replace(path)

    save()
    try:
        log_path = host_output / 'agy.log'
        options = {} if on_start is None else {'on_start': on_start}
        runner.execute(command, log_path, timeout, cwd=output, **options)
        if evidence is not None and log_path.stat().st_size > 4 * 1024 * 1024:
            raise ValueError('agent transport log exceeds bounded parser input')
        report['status'] = 'process_exited_for_review'
        log = log_path.read_text(encoding='utf-8', errors='replace')
        result = backend_result(log)
        if result is not None:
            report['backend_reported'] = {key: result[key] for key in
                ('conversation_id', 'status', 'duration_seconds', 'num_turns', 'usage') if key in result}
            if result.get('status') != 'SUCCESS':
                report['status'] = 'backend_failed'
            elif json_schema is not None:
                payload = result.get('structured_output')
                if isinstance(payload, dict):
                    artifact = output / expected[0]
                    with artifact.open('x') as stream:
                        json.dump(payload, stream, indent=2)
                else:
                    report['status'] = 'missing_structured_result'
        else:
            report['status'] = 'missing_backend_result'
        if any(line.startswith('[agy] print timeout') for line in log.splitlines()):
            report['status'] = 'partial'
        missing = [name for name in expected if not (output / name).is_file()]
        report['missing_expected_artifacts'] = missing
        if missing and report['status'] == 'process_exited_for_review':
            report['status'] = 'missing_result'
    except Exception as error:
        report.update(status='failed', error=str(error))
        raise
    finally:
        # An exhausted quota did no work; callers may retry after the reset.
        if report['status'] in {'failed', 'backend_failed', 'missing_backend_result'} and log_path.is_file():
            quota = quota_signal(log_path.read_text(encoding='utf-8', errors='replace'))
            if quota is not None:
                report.update(status='provider_quota', quota=quota)
        after = workspace_identity(repo, output)
        report['workspace_after'] = after
        report['workspace_changed'] = after != before
        if after != before:
            report['status'] = 'workspace_changed_requires_review'
        save()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('task', type=Path)
    parser.add_argument('--repo', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--timeout', type=int, default=360)
    parser.add_argument('--expect', action='append', default=[])
    args = parser.parse_args()
    try:
        report = dispatch(args.task, args.repo, args.output, args.timeout, args.expect)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(report['status'])
    return 0 if report['status'] == 'process_exited_for_review' else 2


if __name__ == '__main__':
    sys.exit(main())
