#!/usr/bin/env python3
# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Dispatch one persisted harness decision through an existing lab adapter."""

import argparse
from contextlib import closing
import fcntl
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

import dispatch_agy
from harness_replay import Action, read_evidence, replay
import queue_control


class QueueJob(BaseModel):
    model_config = ConfigDict(extra='forbid')

    kind: Literal['queue']
    queue: Path
    output: Path


class AgentJob(BaseModel):
    model_config = ConfigDict(extra='forbid')

    kind: Literal['agent']
    task: Path
    repo: Path
    output: Path
    timeout: int = Field(default=360, ge=30, le=900)
    model: str | None = Field(default=None, pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,80}$')
    response_schema: Path | None = None


Job = Annotated[QueueJob | AgentJob, Field(discriminator='kind')]
JOB = TypeAdapter(Job)
ARTIFACT = {
    'research_brief': 'brief.json',
    'batch_review': 'review.json',
    'deep_research': 'findings.json',
    'request_review': 'review.md',
    'request_proposal': 'proposals.json',
}
ACTION_JOB = {**dict.fromkeys(ARTIFACT, 'agent'), 'select_next_cell': 'queue'}


def resolve_job(job: Job) -> Job:
    fields = ('queue', 'output') if isinstance(job, QueueJob) else ('task', 'repo', 'output')
    if isinstance(job, AgentJob) and job.response_schema is not None:
        fields += ('response_schema',)
    return job.model_copy(update={name: getattr(job, name).resolve() for name in fields})


def digest_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fingerprint(job: Job) -> str:
    source = job.queue if isinstance(job, QueueJob) else job.task
    payload = dict(job=job.model_dump(mode='json', exclude_none=True), source_sha256=digest_file(source))
    if isinstance(job, AgentJob) and job.response_schema is not None:
        payload['schema_sha256'] = digest_file(job.response_schema)
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def claim(database: Path, run_id: str, action: str, job_hash: str) -> bool:
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            'CREATE TABLE IF NOT EXISTS harness_actions ('
            'run_id TEXT, action TEXT, fingerprint TEXT NOT NULL, '
            'PRIMARY KEY (run_id, action))')
        cursor = connection.execute(
            'INSERT OR IGNORE INTO harness_actions VALUES (?, ?, ?)', (run_id, action, job_hash))
        if cursor.rowcount == 1:
            return True
        previous, = connection.execute(
            'SELECT fingerprint FROM harness_actions WHERE run_id=? AND action=?',
            (run_id, action)).fetchone()
        if previous != job_hash:
            raise ValueError('action is already bound to a different dispatch job')
        return False


def agent_receipt(job: AgentJob, action: Action) -> dict:
    receipt = job.output / 'evidence/dispatch.json'
    if not receipt.is_file():
        return dict(status='dispatch_unverified', evidence=str(receipt))
    report = json.loads(receipt.read_text())
    status = report['status']
    if status == 'running':
        # The receipt may survive the dispatcher. Only its live lock can
        # establish that this controller is still handling the delivery.
        try:
            with (job.output / 'dispatch.lock').open('rb') as lease:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return dict(status='running', evidence=str(receipt))
        except FileNotFoundError:
            pass
        return dict(status='dispatch_unverified', evidence=str(receipt))
    result = dict(status=status, evidence=str(receipt))
    if status == 'process_exited_for_review':
        artifact = job.output / 'agent' / ARTIFACT[action]
        if (report.get('workspace_changed') is not False
                or report.get('task_sha256') != digest_file(job.task)
                or artifact.is_symlink() or not artifact.is_file() or not artifact.stat().st_size):
            return dict(status='invalid_receipt', evidence=str(receipt))
        result.update(status='received', artifact=str(artifact), artifact_sha256=digest_file(artifact))
    return result


def reconcile(job: Job, action: Action) -> dict:
    if isinstance(job, QueueJob):
        result = queue_control.control(job.queue, job.output, False)
        return dict(status='dispatch_unverified' if result['state'] == 'inactive' else result['state'],
                    evidence=result['evidence'], cells=result['cells'])
    return agent_receipt(job, action)


def start(job: Job, action: Action, context: Path) -> dict:
    if isinstance(job, QueueJob):
        result = queue_control.control(job.queue, job.output, True)
        return dict(status=result['state'], evidence=result['evidence'], cells=result['cells'])
    job.output.mkdir(parents=True, exist_ok=True)
    with (job.output / 'dispatch.lock').open('ab') as lease:
        fcntl.flock(lease, fcntl.LOCK_EX)
        files = (ARTIFACT[action], 'report.md') if action == 'deep_research' else (ARTIFACT[action],)
        effort = {'research_brief': 'medium', 'batch_review': 'medium', 'deep_research': 'xhigh'}.get(action, 'low')
        dispatch_agy.dispatch(job.task, job.repo, job.output / 'agent', job.timeout, files,
                              effort=effort, model=job.model, evidence=job.output / 'evidence',
                              context_dirs=() if job.response_schema else (context,), json_schema=job.response_schema)
    return agent_receipt(job, action)


def dispatch(database: Path, run_id: str, cell: str, report: Path, action: Action, job: Job) -> dict:
    decision = replay(database, run_id, read_evidence(cell, report))
    if action not in decision['actions'] or ACTION_JOB.get(action) != job.kind:
        raise ValueError('dispatch job does not match a runnable action for this decision')
    return deliver(database, run_id, action, job, report.resolve().parent)


def deliver(database: Path, run_id: str, action: Action, job: Job, context: Path) -> dict:
    if ACTION_JOB.get(action) != job.kind:
        raise ValueError('dispatch job does not match the action')
    job = resolve_job(job)
    if not claim(database, run_id, action, fingerprint(job)):
        return reconcile(job, action)
    before = reconcile(job, action)
    if before['status'] != 'dispatch_unverified':
        return before
    if isinstance(job, AgentJob) and job.output.exists():
        return before
    try:
        return start(job, action, context)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        result = reconcile(job, action)
        return dict(result, error=str(error))


class ResearchDelivery(BaseModel):
    model_config = ConfigDict(extra='forbid')

    database: Path
    run_id: str
    job: AgentJob
    context: Path


def main() -> None:
    if sys.argv[1:2] == ['research-worker']:
        parser = argparse.ArgumentParser(description='Run one claimed research job')
        parser.add_argument('spec', type=Path)
        args = parser.parse_args(sys.argv[2:])
        spec = ResearchDelivery.model_validate_json(args.spec.read_bytes())
        print(json.dumps(deliver(spec.database, spec.run_id, 'deep_research', spec.job, spec.context)))
        return

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, required=True)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--cell', required=True)
    parser.add_argument('--action', choices=('select_next_cell', 'request_review', 'request_proposal'), required=True)
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    try:
        result = dispatch(args.database, args.run_id, args.cell, args.report,
                          args.action, JOB.validate_json(args.job.read_bytes()))
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, str(error) + '\n')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
