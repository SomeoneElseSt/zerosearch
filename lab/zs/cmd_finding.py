"""zs finding - post and list findings (Snap checks novelty and wedge)."""

import zslib


def register(subparsers) -> None:
    parser = subparsers.add_parser("finding", help="team findings")
    inner = parser.add_subparsers(dest="finding_cmd", required=True)

    post = inner.add_parser("post", help="post a finding")
    post.add_argument("--title", required=True)
    post.add_argument("--summary", required=True)
    post.add_argument("--task-id", default="")
    post.add_argument("--exp-id", default="")

    listing = inner.add_parser("list", help="list findings")
    listing.add_argument("--novel", action="store_true", help="only findings Snap judged novel")

    parser.set_defaults(fn=run)


def run(args) -> int:
    if args.finding_cmd == "list":
        return listing(args)
    return post(args)


def post(args) -> int:
    status, payload = zslib.hub("POST", "/findings", {
        "agent_id": zslib.AGENT_ID, "task_id": args.task_id or zslib.TASK_ID or None,
        "title": args.title, "summary": args.summary, "exp_id": args.exp_id or None,
    })
    if status != 200:
        return zslib.show(status, payload)
    print(f"posted {payload.get('finding_id')} (novel p={payload.get('novel')}, "
          f"wedge p={payload.get('wedge')})")
    return 0


def listing(args) -> int:
    status, payload = zslib.hub("GET", "/findings", params={"novel": 1 if args.novel else 0})
    if status != 200:
        return zslib.show(status, payload)
    findings = payload if isinstance(payload, list) else payload.get("findings") or []
    if not findings:
        print("no findings")
        return 0
    for finding in findings:
        print(f"{finding.get('id')}  {finding.get('agent_id')}  {finding.get('title')}")
        print(f"  novel={finding.get('novel')} wedge={finding.get('wedge')} "
              f"task={finding.get('task_id') or '-'}")
        print(f"  {finding.get('summary')}")
    return 0
