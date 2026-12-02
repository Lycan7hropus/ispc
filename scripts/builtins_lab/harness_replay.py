#!/usr/bin/env python3
# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Replay archived campaign verdicts through the harness without external effects."""

import argparse
import fcntl
import hashlib
import json
from pathlib import Path
from typing import Literal, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict

# Terminal verdicts only. A staged screen that may proceed (screen_pass,
# screen_uncertain) is not a verdict: it continues to confirmation, so replay
# and dispatch refuse it. A failed evaluation stops the campaign elsewhere.
Verdict = Literal['confirmed_for_review', 'regression', 'control_moved', 'aa_gate_failed',
                  'no_material_improvement', 'duplicate_emission', 'inconclusive',
                  'screen_regression', 'deferred_noisy_baseline',
                  'validated_for_review', 'holdout_pending', 'finalist_rejected']
Action = Literal['batch_review', 'research_brief', 'deep_research', 'request_review', 'select_next_cell', 'request_proposal', 'defer_baseline']


class ArchiveReport(BaseModel):
    status: Verdict
    finished: bool | None = None


class Evidence(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)

    cell: str
    report: str
    sha256: str
    verdict: Verdict


class Decision(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    actions: list[Action]


class State(TypedDict, total=False):
    evidence: dict[str, str]
    decision: dict[str, list[Action]]


def read_evidence(cell: str, path: Path) -> Evidence:
    path = path.resolve(strict=True)
    raw = path.read_bytes()
    report = ArchiveReport.model_validate_json(raw, strict=True)
    # Evaluation reports carry a completion marker. A standalone paired A/A
    # report can instead end with an explicit failed stability gate.
    if report.finished is not True:
        data = json.loads(raw)
        gate = data.get('aa_gate')
        if (report.finished is not None or report.status != 'aa_gate_failed'
                or not isinstance(gate, dict) or gate.get('passed') is not False):
            raise ValueError('replay requires a terminal archived verdict')
    return Evidence(cell=cell, report=str(path), sha256=hashlib.sha256(raw).hexdigest(), verdict=report.status)


def verdict(state: State) -> Verdict:
    return Evidence.model_validate(state['evidence']).verdict


def confirmed(_: State) -> State:
    return {'decision': Decision(actions=['request_review', 'select_next_cell']).model_dump()}


def regressed(_: State) -> State:
    return {'decision': Decision(actions=['request_proposal']).model_dump()}


def unstable_baseline(_: State) -> State:
    return {'decision': Decision(actions=['defer_baseline']).model_dump()}


def inconclusive(_: State) -> State:
    return {'decision': Decision(actions=['select_next_cell']).model_dump()}


def build_graph(checkpointer: SqliteSaver, pause: bool):
    graph = StateGraph(State)
    routes = {
        'confirmed_for_review': 'confirmed_for_review',
        'regression': 'regression',
        'control_moved': 'regression',
        'duplicate_emission': 'regression',
        'no_material_improvement': 'regression',
        'aa_gate_failed': 'aa_gate_failed',
        'inconclusive': 'inconclusive',
        # Staged screen verdicts reuse the nodes of their full-protocol equivalents.
        'screen_regression': 'regression',
        'deferred_noisy_baseline': 'aa_gate_failed',
        # Finalist validation: suites passed (holdout optional) or the finalist was rejected.
        'validated_for_review': 'confirmed_for_review',
        'holdout_pending': 'confirmed_for_review',
        'finalist_rejected': 'regression',
    }
    nodes = {
        'confirmed_for_review': confirmed, 'regression': regressed,
        'aa_gate_failed': unstable_baseline, 'inconclusive': inconclusive,
    }
    for name, node in nodes.items():
        graph.add_node(name, node)
        graph.add_edge(name, END)
    graph.add_conditional_edges(START, verdict, routes)
    return graph.compile(checkpointer=checkpointer, interrupt_before=list(nodes) if pause else None)


def replay(database: Path, run_id: str, evidence: Evidence, *, pause: bool = False) -> dict:
    config = {'configurable': {'thread_id': run_id}}
    frozen = evidence.model_dump()
    # Serialize the checkpoint read and update across local controllers.
    # The lock covers graph bookkeeping only, never execution of an adapter.
    database = database.resolve()
    lock_path = database.with_name(database.name + '.lock')
    with lock_path.open('ab') as lock, SqliteSaver.from_conn_string(str(database)) as checkpoints:
        fcntl.flock(lock, fcntl.LOCK_EX)
        graph = build_graph(checkpoints, pause)
        saved = graph.get_state(config)
        if saved.values:
            if saved.values['evidence'] != frozen:
                raise ValueError('run ID already bound to different evidence')
            if saved.next and not pause:
                graph.invoke(None, config, durability='sync')
        else:
            graph.invoke({'evidence': frozen}, config, durability='sync')
        saved = graph.get_state(config)
        decision = saved.values.get('decision')
        return {
            'state': 'paused' if saved.next else 'complete',
            'evidence': frozen,
            'actions': Decision.model_validate(decision).actions if decision else [],
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, required=True)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--cell', required=True)
    parser.add_argument('--pause', action='store_true', help='stop before recording the decision')
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    try:
        result = replay(args.database, args.run_id, read_evidence(args.cell, args.report), pause=args.pause)
    except (OSError, ValueError) as error:
        parser.exit(1, str(error) + chr(10))
    print(json.dumps(result))


if __name__ == '__main__':
    main()
