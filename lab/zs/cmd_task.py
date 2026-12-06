"""zs task - the lab task graph: create, list, show, claim, close."""

import zslib


def register(subparsers) -> None:
    parser = subparsers.add_parser("task", help="the lab task graph")
    inner = parser.add_subparsers(dest="task_cmd", required=True)

    create = inner.add_parser("create", help="create a task (Snap checks novelty)")
    create.add_argument("--title", required=True)
    create.add_argument("--brief", required=True)
    create.add_argument("--source-task-ids", default="",
                        help="comma-separated ids of tasks this one builds on")
    create.add_argument("--created-by", default="")

    listing = inner.add_parser("list", help="list tasks")
    listing.add_argument("--status", choices=["open", "claimed", "closed"])

    show = inner.add_parser("show", help="one task, with its parent tasks")
    show.add_argument("task_id")

    claim = inner.add_parser("claim", help="claim an open task")
    claim.add_argument("task_id")
    claim.add_argument("--agent", default="")

    close = inner.add_parser("close", help="close a task with what was learned")
    close.add_argument("task_id")
    close.add_argument("--outcome", required=True)
    close.add_argument("--agent", default="")

    parser.set_defaults(fn=run)


def run(args) -> int:
    handlers = {"create": create, "list": listing, "show": show,
                "claim": claim, "close": close}
    return handlers[args.task_cmd](args)


def create(args) -> int:
    source_ids = [item.strip() for item in args.source_task_ids.split(",") if item.strip()]
    status, payload = zslib.hub("POST", "/tasks", {
        "title": args.title, "brief": args.brief,
        "source_task_ids": source_ids,
        "created_by": args.created_by or zslib.AGENT_ID,
    })
    if status != 200:
        return zslib.show(status, payload)
    print(f"created {payload.get('task_id')} "
          f"(novel p={payload.get('p_novel')}, closest {payload.get('closest')})")
    return 0


def listing(args) -> int:
    status, payload = zslib.hub("GET", "/tasks", params={"status": args.status})
    if status != 200:
        return zslib.show(status, payload)
    tasks = payload if isinstance(payload, list) else payload.get("tasks") or []
    if not tasks:
        print("no tasks")
        return 0
    for task in tasks:
        owner = task.get("agent_id") or "-"
        print(f"{task.get('id')}  [{task.get('status')}]  {owner}  {task.get('title')}")
    return 0


def show(args) -> int:
    status, payload = zslib.hub("GET", f"/tasks/{args.task_id}")
    if status != 200:
        return zslib.show(status, payload)
    print(f"{payload.get('id')} [{payload.get('status')}] {payload.get('title')}")
    print(f"  brief: {payload.get('brief')}")
    print(f"  agent: {payload.get('agent_id') or '-'}  created_by: {payload.get('created_by')}")
    for parent in payload.get("parents") or []:
        print(f"  parent {parent.get('id')}: {parent.get('title')} - {parent.get('brief')}")
    if payload.get("outcome"):
        print(f"  outcome: {payload.get('outcome')}")
    return 0


def claim(args) -> int:
    status, payload = zslib.hub("POST", f"/tasks/{args.task_id}/claim",
                                {"agent_id": args.agent or zslib.AGENT_ID})
    if status != 200:
        return zslib.show(status, payload)
    print(f"claimed {args.task_id} for {(payload.get('task') or {}).get('agent_id')}")
    return 0


def close(args) -> int:
    status, payload = zslib.hub("POST", f"/tasks/{args.task_id}/close",
                                {"agent_id": args.agent or zslib.AGENT_ID,
                                 "outcome": args.outcome})
    if status != 200:
        return zslib.show(status, payload)
    print(f"closed {args.task_id}: {args.outcome}")
    return 0
