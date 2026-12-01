# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Shared routing for bounded builtin optimization rounds."""

from collections.abc import Callable
from typing import TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph


class RoundState(TypedDict):
    proceed: bool


def run_rounds(
    *,
    prepare: Callable[[], bool],
    propose: Callable[[], bool],
    evaluate: Callable[[], bool],
    decide: Callable[[], bool],
    round_limit: int,
    checkpointer: BaseCheckpointSaver | None = None,
    startup: Callable[[], None] | None = None,
) -> None:
    """Route one round at a time; each adapter reconciles its durable evidence on entry.

    Stage callbacks return whether to advance. Adapters keep their effect
    receipts. With a checkpointer, LangGraph resumes at the pending stage.
    Existing ledger-based callers recover through prepare.
    """
    graph = StateGraph(RoundState)
    graph.add_node("prepare", lambda _: {"proceed": prepare()})
    graph.add_node("propose", lambda _: {"proceed": propose()})
    graph.add_node("evaluate", lambda _: {"proceed": evaluate()})
    graph.add_node("decide", lambda _: {"proceed": decide()})
    if startup is None:
        graph.add_edge(START, "prepare")
    else:
        def research(_):
            startup()
            return {"proceed": True}

        graph.add_node("research", research)
        graph.add_edge(START, "research")
        graph.add_edge("research", "prepare")

    def connect(stage, following):
        graph.add_conditional_edges(
            stage, lambda state: state["proceed"], {True: following, False: END}
        )

    connect("prepare", "propose")
    connect("propose", "evaluate")
    connect("evaluate", "decide")
    connect("decide", "prepare")
    workflow = graph.compile(checkpointer=checkpointer)
    config = {"recursion_limit": 4 * round_limit + 4}
    if checkpointer is None:
        workflow.invoke({"proceed": True}, config)
        return
    config["configurable"] = {"thread_id": "campaign"}
    saved = workflow.get_state(config)
    if saved.next:
        workflow.invoke(None, config, durability="sync")
    elif not saved.values:
        workflow.invoke({"proceed": True}, config, durability="sync")
