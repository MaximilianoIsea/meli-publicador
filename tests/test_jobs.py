"""Cola de tareas de la web y tope de gasto diario."""

from datetime import timedelta

from meli.db.models import Job, JobStatus, VisionAnalysis, utcnow
from meli.orchestrator.jobs import JobQueue
from meli.orchestrator.spending import check_budget, spent, today_start
from test_identification import analyzed_product, root, sessions  # noqa: F401
from helpers import vision_result


def test_queue_runs_in_order_never_duplicates_and_survives_errors(sessions):  # noqa: F811
    ran = []

    def boom(pid, params, progress):
        raise RuntimeError("falló la API")

    def ok(pid, params, progress):
        progress("trabajando")
        ran.append(pid)
        return ["hecho"]

    queue = JobQueue(sessions, {"ok": ok, "boom": boom})
    first = queue.enqueue("ok", None, estimate_usd=0.2)
    assert queue.enqueue("ok", None) == first  # ya en curso: no se paga dos veces
    queue.enqueue("boom")
    assert queue.run_next() == first and queue.run_next() is not None and queue.run_next() is None
    with sessions() as s:
        jobs = {j.kind: j for j in s.query(Job)}
    assert (jobs["ok"].status, jobs["ok"].result, jobs["ok"].progress) == (JobStatus.DONE, ["hecho"], "trabajando")
    assert jobs["boom"].status == JobStatus.ERROR and "falló la API" in jobs["boom"].error


def test_running_jobs_are_marked_interrupted_and_not_relaunched(sessions):  # noqa: F811
    with sessions.begin() as s:
        s.add(Job(kind="investigar", status=JobStatus.RUNNING))
    ran = []
    queue = JobQueue(sessions, {"investigar": lambda pid, params, progress: ran.append(1) or []})
    assert queue.recover() == 1
    assert queue.run_next() is None and ran == []
    with sessions() as s:
        assert s.query(Job).one().status == JobStatus.INTERRUPTED


def test_spend_today_and_budget(sessions, root):  # noqa: F811
    analyzed_product(sessions, root, vision_result())
    with sessions.begin() as s:
        old = s.query(VisionAnalysis).one()
        old.input_tokens, old.output_tokens, old.model = 100_000, 10_000, "claude-opus-5-5"  # US$ 0,60
        s.add(VisionAnalysis(product_id=old.product_id, fingerprint="x", model="claude-opus-5-5", result={},
                             condition_decision={}, input_tokens=100_000, output_tokens=10_000,
                             created_at=today_start() - timedelta(days=2)))
    assert round(spent(sessions).vision, 2) == 1.20
    assert round(spent(sessions, today_start()).vision, 2) == 0.60
    assert check_budget(sessions, 3.0, 2.5).over and not check_budget(sessions, 3.0, 1.0).over
    assert not check_budget(sessions, 0, 100).over  # 0 = sin tope
