"""单图编排。图检查点只保存控制信息，显式会话在独立受控表中保留快照。"""

from time import monotonic
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .query_state import local_saver, open_thread, record_steps, save_choice, stale


class Control(TypedDict, total=False):
    next_step: str
    revision: int
    kind: str
    options: dict[str, str | list[str]]
    selected: str | list[str]
    period: str
    date_choice: str
    day: str | None
    today: str
    fingerprint: str
    intent: dict[str, str | bool]
    windows: dict[str, list[int]]


def _choose(state: Control):
    # interrupt 恢复时会从本节点第一行重新执行，网络和写入操作都在其他节点。
    answer = interrupt({"revision": state["revision"]})
    if answer not in state["options"]:
        raise stale()
    value = state["options"][answer]
    choice = {"selected": value, "next_step": "resolve"}
    if state["kind"] == "period":
        choice["period"] = value
    if state["kind"] == "date_choice":
        choice["date_choice"] = value
    return choice


def _next(state):
    return state["next_step"]


def _node(run, name):
    def execute(state):
        run.check_cancel()
        start = monotonic()
        try:
            return getattr(run, name)(state)
        finally:
            n = {
                "read": run.coverage["read"],
                "answer": len(run.result["claims"]),
                "assess": len(run.inputs),
            }.get(name, run.coverage["matched"])
            run.steps.append((name, n, round(1000 * (monotonic() - start))))

    return execute


def build_graph(run, saver):
    graph = StateGraph(Control)
    paths = {
        "resolve": ["plan", "choose", "finish", "read"],
        "plan": ["catalog", "retrieve", "enumerate_docs"],
        "catalog": ["finish"],
        "retrieve": ["read", "enumerate_docs"],
        "enumerate_docs": ["read"],
        "read": ["assess"],
        "assess": ["choose", "answer", "finish"],
        "answer": ["finish"],
    }
    for node, targets in paths.items():
        graph.add_node(node, _node(run, "decide" if node == "plan" else node))
        graph.add_conditional_edges(node, _next, {n: END if n == "finish" else n for n in targets})
    graph.add_node("choose", _choose)
    # 有会话的反馈在独立线程上恢复暂停节点，保留原线程到结果原子落库。
    graph.add_edge(START, "choose" if run.source_thread_id else "resolve")
    graph.add_edge("choose", "resolve")
    return graph.compile(checkpointer=saver, name="myrag_m4")


def execute(run):
    if run.quick:
        run.result.update(route="quick", operation="quick", message=run.quick, scope={})
        return run.result
    if not run.thread_id:
        run.thread_id = open_thread(run)
    config = {"configurable": {"thread_id": str(run.thread_id)}, "recursion_limit": 24}
    with local_saver(run.settings) as saver:
        paused = False
        try:
            graph = build_graph(run, saver)
            start = {"revision": 0}
            if run.source_thread_id:
                source = graph.get_state({"configurable": {"thread_id": str(run.source_thread_id)}})
                if not source.interrupts or source.values.get("next_step") != "choose":
                    raise stale()
                run.check_cancel()
                graph.invoke(source.values, config, durability="exit")
            if run.body.feedback:
                if not graph.get_state(config).interrupts:
                    raise stale()
                start = Command(resume=run.body.feedback.option_id)
            outcome = graph.invoke(start, config, durability="exit")
            run.guard()
            record_steps(run)
            if outcome.get("__interrupt__"):
                save_choice(run)
                paused = True
                run.emit("clarification", clarification=run.result["clarification"])
            return run.result
        finally:
            if not paused:
                saver.delete_thread(str(run.thread_id))
