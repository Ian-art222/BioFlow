"""Task identity is explicit. Text-only records remain individually addressable."""

from ..core.errors import ConflictError, NotFoundError, UsageError
from ..core.ids import new_id


def identity(task):
    if task.get("task_id"):
        return task["task_id"], task["step_id"], task["epoch"]
    return (task["task"].strip(),)


def fields(task):
    return {
        k: task[k] for k in ("task_id", "step_id", "task_status", "replaces_task_id") if k in task
    }


def candidates(repo, title, *, session_key=None, module_id=None, branch_id=None):
    seen = set()
    matches = []
    for cp in repo.task_history(session_key=session_key, module_id=module_id, branch_id=branch_id):
        task = cp["task"]
        tid = task.get("task_id")
        if tid and tid in seen:
            continue
        if tid:
            seen.add(tid)
        if task.get("task", "").strip() == title.strip():
            matches.append(
                {
                    "checkpoint_id": cp["id"],
                    "task_id": tid,
                    "session_key": cp["session_key"],
                    "module_id": cp["module_id"],
                    "branch_id": cp["branch_id"],
                    "created_at": cp["created_at"],
                }
            )
    return matches


def select(repo, task_id, **scope):
    if task_id is None:
        return repo.latest_checkpoint(**scope)
    if not task_id.strip():
        raise UsageError("任务 ID 不能为空")
    return next(
        (
            cp
            for cp in repo.task_history(identifier=task_id, **scope)
            if cp["task"].get("task_id") == task_id
        ),
        None,
    )


def current(repo, tid):
    for cp in repo.task_history(identifier=tid, include_context=True):
        if cp["task"].get("replaces_task_id") == tid:
            raise ConflictError("任务已被替代", details={"replacement": cp["task"]["task_id"]})
        if cp["task"].get("task_id") == tid:
            return cp
    raise NotFoundError("项目中没有此任务 ID")


def bind(session, repo, spec):
    action, tid = spec.task_action, spec.task_id
    if not tid and action == "save":
        if spec.step_id:
            raise UsageError("指定步骤时请提供任务 ID 或显式创建任务")
        latest = repo.latest_checkpoint(spec.session_key, include_context=True)
        if latest and repo.has_structured_task(spec.session_key, spec.task):
            choices = candidates(
                repo,
                spec.task,
                session_key=spec.session_key,
                module_id=spec.module_id,
                branch_id=spec.branch_id,
            )
            if any(choice["task_id"] for choice in choices):
                raise ConflictError(
                    "请指定任务 ID 或显式创建新任务", details={"candidates": choices}
                )
        if latest and latest["task"].get("task_id"):
            latest = None
        return latest, {}
    if not spec.task.strip():
        raise UsageError("任务名不能为空")
    previous = None
    extra = {}
    step = spec.step_id
    epoch = 1
    if action == "create":
        if tid:
            raise UsageError("创建任务时由项目签发任务 ID")
    else:
        if not tid:
            raise UsageError("此操作需要明确指定 task_id")
        previous = current(repo, tid)
        old = previous["task"]
        if (spec.module_id, spec.branch_id) != (previous["module_id"], previous["branch_id"]):
            raise ConflictError("模块或分支与任务范围不一致")
        if action == "replace":
            extra["replaces_task_id"] = tid
            previous = None
            tid = None
        else:
            if spec.task != old["task"] and action != "rename":
                raise ConflictError("更改任务名需显式指定 rename")
            if old["task_status"] == "completed" and action != "reopen":
                raise ConflictError("已完成任务须先显式重开")
            if action == "reopen" and spec.completed_steps:
                raise UsageError("重开时请清空已完成步骤")
            step = step or old["step_id"]
            epoch = old["epoch"] + int(action == "reopen")
    return previous, {
        "project_id": session.project_id,
        "task_id": tid or new_id(),
        "step_id": step or new_id(),
        "task_action": action,
        "task_status": "completed" if action == "complete" else "open",
        "epoch": epoch,
        **extra,
    }
