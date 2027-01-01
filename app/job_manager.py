import asyncio
import time
from typing import Any, Callable, Coroutine, Dict, List, Optional, Set


class ChatJob:
    """
    Detached background generation job for a conversation turn.
    Survives browser window close, page refresh, and tab switching; saves finished
    assistant messages directly to SQLite and lets any newly opened window reattach live.
    """

    def __init__(
        self,
        stream_id: str,
        conv_id: str,
        turn_group_id: str,
        user_message: Dict[str, Any],
        title: str,
        mode: str,
        providers: List[str],
        is_second_opinion: bool = False,
    ) -> None:
        self.stream_id = stream_id
        self.conv_id = conv_id
        self.turn_group_id = turn_group_id
        self.user_message = user_message
        self.title = title
        self.mode = mode
        self.providers = list(providers)
        self.is_second_opinion = is_second_opinion
        self.started_at = time.time()
        self.status = "running"  # "running" | "completed" | "cancelled"
        self.cancelled = False
        self.context_stats: Optional[Dict[str, Any]] = None
        self.tasks: List[asyncio.Task] = []
        self.coordinator_task: Optional[asyncio.Task] = None
        self.subscribers: Set[asyncio.Queue] = set()
        self.provider_states: Dict[str, Dict[str, Any]] = {
            p: {
                "status": "running",  # "running" | "done" | "error" | "cancelled"
                "stage": "正在思考",
                "raw": "",
                "thinking": "",
                "error": "",
                "duration_ms": 0,
                "message": None,
            }
            for p in self.providers
        }

    def snapshot(self) -> Dict[str, Any]:
        return {
            "stream_id": self.stream_id,
            "conv_id": self.conv_id,
            "turn_group_id": self.turn_group_id,
            "title": self.title,
            "mode": self.mode,
            "providers": list(self.providers),
            "is_second_opinion": self.is_second_opinion,
            "started_at": self.started_at,
            "status": self.status,
            "provider_states": {
                p: {
                    "status": st["status"],
                    "stage": st["stage"],
                    "raw": st["raw"],
                    "thinking": st["thinking"],
                    "error": st["error"],
                    "duration_ms": st["duration_ms"],
                    "message": st["message"],
                }
                for p, st in self.provider_states.items()
            },
        }

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)

    def broadcast(self, evt: Optional[Dict[str, Any]]) -> None:
        for q in list(self.subscribers):
            try:
                q.put_nowait(evt)
            except Exception:
                self.subscribers.discard(q)

    def apply_event(self, evt: Dict[str, Any]) -> None:
        etype = evt.get("type", "")
        prov = evt.get("provider", "")
        st = self.provider_states.get(prov)
        if st is not None:
            if etype == "status":
                if evt.get("text"):
                    st["stage"] = str(evt["text"])
            elif etype == "delta":
                st["stage"] = "正在输出"
                st["raw"] += str(evt.get("text") or "")
            elif etype == "thinking":
                st["stage"] = "正在深度思考"
                st["thinking"] += str(evt.get("text") or "")
            elif etype == "error":
                st["status"] = "error"
                st["stage"] = "已中断"
                st["error"] = str(evt.get("error") or "执行出错")
            elif etype == "done":
                st["status"] = "done"
                st["stage"] = "✓ 完成"
                st["duration_ms"] = int(evt.get("duration_ms") or 0)
                if evt.get("content") and not st["raw"]:
                    st["raw"] = str(evt["content"])
                if evt.get("message"):
                    st["message"] = evt["message"]
        self.broadcast(evt)


ACTIVE_JOBS: Dict[str, ChatJob] = {}
CONV_ACTIVE_JOB: Dict[str, str] = {}  # conv_id -> stream_id


def register_job(job: ChatJob) -> None:
    ACTIVE_JOBS[job.stream_id] = job
    CONV_ACTIVE_JOB[job.conv_id] = job.stream_id


def get_job(stream_id: str) -> Optional[ChatJob]:
    return ACTIVE_JOBS.get(stream_id)


def get_active_job_for_conv(conv_id: str) -> Optional[ChatJob]:
    sid = CONV_ACTIVE_JOB.get(conv_id)
    if not sid:
        return None
    job = ACTIVE_JOBS.get(sid)
    if job and job.status == "running":
        return job
    return None


def has_active_jobs() -> bool:
    return any(j.status == "running" for j in ACTIVE_JOBS.values())


def list_active_jobs() -> List[Dict[str, Any]]:
    out = []
    for j in list(ACTIVE_JOBS.values()):
        if j.status == "running":
            out.append(
                {
                    "stream_id": j.stream_id,
                    "conv_id": j.conv_id,
                    "title": j.title,
                    "turn_group_id": j.turn_group_id,
                    "providers": list(j.providers),
                    "started_at": j.started_at,
                }
            )
    return out


async def _retire_job_later(stream_id: str, delay_sec: float = 8.0) -> None:
    await asyncio.sleep(delay_sec)
    job = ACTIVE_JOBS.get(stream_id)
    if job and job.status != "running":
        ACTIVE_JOBS.pop(stream_id, None)


def finish_job(
    job: ChatJob,
    context_stats: Optional[Dict[str, Any]] = None,
    cancelled: bool = False,
) -> None:
    if job.status != "running":
        return
    job.status = "cancelled" if cancelled else "completed"
    job.context_stats = context_stats
    if CONV_ACTIVE_JOB.get(job.conv_id) == job.stream_id:
        CONV_ACTIVE_JOB.pop(job.conv_id, None)
    if cancelled:
        for st in job.provider_states.values():
            if st["status"] == "running":
                st["status"] = "cancelled"
                st["stage"] = "已手动停止"
        job.broadcast({"type": "cancelled"})
    job.broadcast({"type": "complete", "context_stats": context_stats})
    job.broadcast(None)
    try:
        asyncio.get_running_loop().create_task(_retire_job_later(job.stream_id))
    except RuntimeError:
        ACTIVE_JOBS.pop(job.stream_id, None)


def cancel_job(stream_id: str, kill_procs_fn: Callable[[str], int]) -> int:
    killed = kill_procs_fn(stream_id)
    job = ACTIVE_JOBS.get(stream_id)
    if job and job.status == "running":
        job.cancelled = True
        for t in job.tasks:
            if not t.done():
                t.cancel()
        if job.coordinator_task and not job.coordinator_task.done():
            job.coordinator_task.cancel()
        finish_job(job, context_stats=None, cancelled=True)
    return killed
