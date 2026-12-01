#!/usr/bin/env python3
# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Validate one confirmed finalist with the full compiler suites and a sealed holdout.

python3 scripts/builtins_lab/finalist_validation.py request.json --policy policy.json \
    --worker worker-1 --confirmation CONFIRM/evaluation.json --output /absolute/new/dir \
    [--holdout SEALED_DIR --host-runnable]

Screen and confirmation skip lit and the functional tests. This stage runs them
once, for a confirmed_for_review report only, on the same worker checkout and
cached baseline the screen used. The sealed POPCNT holdout (popcnt_holdout.py)
then runs on the exact candidate compiler that was measured.

Statuses: validated_for_review (suites and holdout passed), holdout_pending
(suites passed; no holdout configured or it cannot run here), finalist_rejected
(new lit failures, failing functional tests or a failed holdout) and failed
(infrastructure or identity error; the stage raises after saving).
"""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import evaluate
import popcnt_holdout
import run as runner

VALIDATED, PENDING, REJECTED = 'validated_for_review', 'holdout_pending', 'finalist_rejected'
PHASE = 'finalist_validation'


class FinalistValidation(evaluate.Evaluation):
    def verify_confirmation(self, path):
        raw = path.read_bytes()
        confirmed = json.loads(raw)
        self.report['confirmation'] = dict(report=str(path), sha256=hashlib.sha256(raw).hexdigest(),
                                           status=confirmed.get('status'))
        if confirmed.get('phase') != 'confirmation' or confirmed.get('finished') is not True:
            raise ValueError('finalist validation requires a finished confirmation report')
        if confirmed['status'] != 'confirmed_for_review':
            raise ValueError(f"confirmation status {confirmed['status']} is not a finalist")
        for key in evaluate.FROZEN_FIELDS:
            if confirmed.get(key) != json.loads(json.dumps(self.report.get(key))):
                raise ValueError(f'confirmation report {key} differs from this validation')
        screened = confirmed.get('screened') or {}
        if not screened.get('report') or not screened.get('sha256'):
            raise ValueError('confirmation report names no screen receipt')
        return confirmed

    def suites(self):
        """Full lit and functional suites; returns a rejection reason or None."""
        try:
            self.compiler_tests()
        except ValueError as error:
            if str(error).startswith('candidate introduces lit failures'):
                return str(error)
            raise
        except subprocess.CalledProcessError as error:
            if self.report['steps'][-1] == 'candidate-functional':
                return f'functional tests failed: {error}'
            raise
        return None

    def run_holdout(self, holdout, host_runnable):
        holdout = Path(holdout).resolve()
        candidate = self.artifact('candidate-ispc')
        current = popcnt_holdout.state(holdout)
        record = dict(directory=str(holdout), identity=current['identity'])
        self.report['holdout'] = record
        if current['target'] != self.target:
            raise ValueError(f"holdout target {current['target']} differs from packet target {self.target}")
        if f"int{current['word_bits']}" != self.policy['type']:
            raise ValueError('holdout element type differs from the measured case')
        leaks = popcnt_holdout.exposure(holdout, readable_roots=(self.source, self.repo, self.fixture_root))
        if leaks:
            raise ValueError('holdout is exposed to candidates: ' + '; '.join(leaks))
        stages = popcnt_holdout.availability(holdout, candidate, host_runnable)
        record['stages'] = stages
        if not stages['final_validation']['available']:
            record['status'] = 'unavailable'
            return None
        # One ledger entry per measured candidate: patch plus the exact compiler binary.
        key = f"{self.report['patch_sha256']}:{runner.sha256(candidate)}"
        result = popcnt_holdout.evaluate(holdout, key, popcnt_holdout.native_runner(candidate, self.llvm / 'clang++'))
        record.update(status='passed' if result['passed'] else 'failed', candidate=key)
        return bool(result['passed'])

    def validate(self, confirmation, holdout=None, host_runnable=False):
        self.report['phase'] = PHASE
        self.report['holdout_input'] = holdout_input(holdout, host_runnable)

        def body():
            confirmed = self.verify_confirmation(Path(confirmation).resolve())
            screened = self.verify_screen(Path(confirmed['screened']['report']).resolve())
            if self.report['screened']['sha256'] != confirmed['screened']['sha256']:
                raise ValueError('screen report changed since confirmation')
            if not (self.home / 'baseline.json').exists():
                raise ValueError('finalist validation requires the cached baseline the screen used')
            with self.owned_worker():
                with runner.host_access(exclusive=False):
                    self.prepare()
                    self.verify_retained(screened)
                    self.compile_candidate()
                    retained = screened['retained_artifacts']['candidate-ispc']
                    reproduced = runner.sha256(self.out / 'candidate-ispc') == retained
                    self.report['candidate_ispc_reproduced'] = reproduced
                    if not reproduced:
                        raise ValueError('rebuilt compiler differs from the measured candidate')
                    reason = self.suites()
                    passed = None
                    if reason is None and holdout is not None:
                        passed = self.run_holdout(holdout, host_runnable)
                        if passed is False:
                            reason = 'sealed holdout failed'
            if reason:
                self.report.update(status=REJECTED, reason=reason)
            elif passed:
                self.report['status'] = VALIDATED
            else:
                self.report.update(status=PENDING, reason='suites passed; sealed holdout not configured'
                                   if holdout is None else 'suites passed; sealed holdout cannot run here')
        return self.conclude(body)


def holdout_input(holdout, host_runnable):
    return dict(directory=str(Path(holdout).resolve()) if holdout is not None else None,
                host_runnable=host_runnable)


def validate_finalist(policy, request, worker, confirmation, out, *, holdout=None, host_runnable=False):
    """Finalist stage; returns the persisted report. A finished validation is returned without new effects."""
    confirmation = Path(confirmation).resolve()
    existing = evaluate.finished_report(out, PHASE, policy, request)
    if existing:
        recorded = existing.get('confirmation', {})
        if recorded.get('report') != str(confirmation) or recorded.get('sha256') != runner.sha256(confirmation):
            raise ValueError(f'{out} validated a different confirmation report')
        if existing.get('holdout_input') != holdout_input(holdout, host_runnable):
            raise ValueError(f'{out} validated a different holdout configuration')
        if existing['status'] == VALIDATED:
            current = popcnt_holdout.state(Path(holdout).resolve())
            if not current['independent'] or current['identity'] != existing['holdout']['identity']:
                raise ValueError('recorded holdout is no longer independent or has changed')
        return existing
    return FinalistValidation(policy, request, worker, Path(out)).validate(confirmation, holdout, host_runnable)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('request', type=Path)
    parser.add_argument('--policy', required=True, type=Path)
    parser.add_argument('--worker', default='worker-1')
    parser.add_argument('--confirmation', required=True, type=Path, help='finished confirmation evaluation.json')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--holdout', type=Path, help='sealed popcnt_holdout.py directory')
    parser.add_argument('--host-runnable', action='store_true', help='this host can execute the packet target')
    args = parser.parse_args()
    try:
        policy, request = json.loads(args.policy.read_text()), json.loads(args.request.read_text())
        result = validate_finalist(policy, request, args.worker, args.confirmation, args.output,
                                   holdout=args.holdout, host_runnable=args.host_runnable)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        print(f'finalist validation failed: {error}', file=sys.stderr)
        return 1
    print(result['status'])
    return 0 if result['status'] == VALIDATED else 2


if __name__ == '__main__':
    sys.exit(main())
