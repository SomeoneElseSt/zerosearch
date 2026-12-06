"""zs agents - the lab agent roster: list, register, set status."""

import zslib


def register(subparsers) -> None:
    parser = subparsers.add_parser("agents", help="lab agent roster")
    inner = parser.add_subparsers(dest="agents_cmd")

    inner.add_parser("list", help="every registered agent")

    register = inner.add_parser("register", help="register this agent with the hub")
    register.add_argument("--id", default="")
    register.add_argument("--role", choices=["director", "researcher"], default="")
    register.add_argument("--task-id", default="")

    status = inner.add_parser("status", help="set this agent's status")
    status.add_argument("status", help="e.g. running, idle, paused, done")

    parser.set_defaults(fn=run)


def run(args) -> int:
    if args.agents_cmd == "register":
        return register_agent(args)
    if args.agents_cmd == "status":
        return set_status(args)
    return listing()


def listing() -> int:
    status, payload = zslib.hub("GET", "/agents")
    if status != 200:
        return zslib.show(status, payload)
    agents = payload if isinstance(payload, list) else payload.get("agents") or []
    if not agents:
        print("no agents")
        return 0
    for agent in agents:
        print(f"{agent.get('id')}  [{agent.get('status')}]  {agent.get('role')}  "
              f"task={agent.get('task_id') or '-'}  cycle={agent.get('cycle')}  "
              f"step={agent.get('current_step') or '-'}  done={','.join(agent.get('steps_done') or []) or '-'}")
    return 0


def register_agent(args) -> int:
    agent_id = args.id or zslib.AGENT_ID
    role = args.role or zslib.ROLE
    task_id = args.task_id or zslib.TASK_ID or None
    if not agent_id or role not in ("director", "researcher"):
        return zslib.fail("need an agent id and a role (director|researcher)")
    status, payload = zslib.hub("POST", "/agents",
                                {"id": agent_id, "role": role, "task_id": task_id})
    if status != 200:
        return zslib.show(status, payload)
    print(f"registered {agent_id} as {role} (task {task_id or '-'})")
    return 0


def set_status(args) -> int:
    if not zslib.AGENT_ID:
        return zslib.fail("agent_id is not configured")
    status, payload = zslib.hub("POST", f"/agents/{zslib.AGENT_ID}/status",
                                {"status": args.status})
    if status != 200:
        return zslib.show(status, payload)
    print(f"{zslib.AGENT_ID}: {args.status}")
    return 0
