"""Pure scheduler decisions for the lab runner.

Everything here is a function over plain data (hub JSON and a slot record) so
the scheduling rules can be tested without a sandbox, a hub or a GPU.
"""


def free_slots(population: int, running_researchers: int) -> int:
    return max(0, int(population) - int(running_researchers))


def next_researcher_id(launch_id: str, counter: int, letter: str = "r") -> str:
    return f"{launch_id}-{letter}{counter:02d}"


def pick_open_task(tasks: list, reserved: set) -> dict | None:
    """First open task nobody has claimed or reserved, in hub order."""
    for task in tasks:
        task_id = str(task.get("id") or "")
        if not task_id or task_id in reserved:
            continue
        if task.get("status") == "open":
            return task
    return None


def owned_tasks(tasks: list, launch_id: str) -> list:
    """Only tasks this launch's agents created (the hub is shared and global)."""
    prefix = f"{launch_id}-"
    return [task for task in tasks
            if str(task.get("created_by") or "").startswith(prefix)]


def done_in(text: str) -> bool:
    """The agent ended its own work with the DONE marker (uppercase, as a word)."""
    return "DONE" in str(text or "").split()


def retire_reason(settled_text: str, task_status: str, started_at: float,
                  now: float, max_seconds: int) -> str | None:
    """Why a researcher should be retired after a settled turn, or None."""
    if done_in(settled_text):
        return "done"
    if task_status == "closed":
        return "task closed"
    if now - started_at >= max_seconds:
        return "timeout"
    return None


def task_brief(task: dict, parents: list) -> str:
    """The {task} text handed to a researcher persona."""
    lines = [f"Task {task.get('id')}: {task.get('title', '')}", str(task.get("brief") or "")]
    if parents:
        lines.append("Parent tasks (read-only context):")
        for parent in parents:
            lines.append(f"- {parent.get('id')}: {parent.get('title', '')}")
            parent_brief = " ".join(str(parent.get("brief") or "").split())
            if parent_brief:
                lines.append(f"  {parent_brief[:600]}")
    return "\n".join(line for line in lines if line)
