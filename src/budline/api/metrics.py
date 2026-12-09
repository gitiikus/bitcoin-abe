from __future__ import annotations

from collections import Counter
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select

from budline.api.deps import NowDep, SessionDep, get_principal
from budline.db.models import AssessmentRow, BlockRow, DeliveryRow, FarmRow, JobRow

router = APIRouter(tags=["meta"])


class RequestCounter:
    def __init__(self) -> None:
        self.by_route: Counter[tuple[str, int]] = Counter()

    def add(self, route: str, status: int) -> None:
        self.by_route[(route, status)] += 1


def _line(name: str, value: float, **labels: str) -> str:
    if labels:
        inner = ",".join(f'{k}="{v}"' for k, v in sorted(labels.items()))
        return f"{name}{{{inner}}} {value:g}"
    return f"{name} {value:g}"


def render(session, now: datetime, counter: RequestCounter | None, cache=None) -> str:
    lines = ["# TYPE budline_jobs gauge"]
    for job_status, n in session.execute(select(JobRow.status, func.count()).group_by(JobRow.status)):
        lines.append(_line("budline_jobs", n, status=job_status))
    lines.append("# TYPE budline_deliveries_pending gauge")
    pending = session.scalar(select(func.count()).select_from(DeliveryRow).where(DeliveryRow.status == "pending"))
    lines.append(_line("budline_deliveries_pending", pending))
    lines.append("# TYPE budline_evaluation_age_seconds gauge")
    newest = session.execute(
        select(FarmRow.name, func.max(AssessmentRow.evaluated_at))
        .join(BlockRow, BlockRow.farm_id == FarmRow.id)
        .join(AssessmentRow, AssessmentRow.block_id == BlockRow.id, isouter=True)
        .group_by(FarmRow.name)
    ).all()
    for name, at in newest:
        if at is not None:
            lines.append(_line("budline_evaluation_age_seconds", max((now - at).total_seconds(), 0), farm=name))
    if counter is not None:
        lines.append("# TYPE budline_http_requests counter")
        for (route, code), n in sorted(counter.by_route.items()):
            lines.append(_line("budline_http_requests", n, route=route, status=str(code)))
    if cache is not None:
        lines.append("# TYPE budline_cache_hits counter")
        lines.append(_line("budline_cache_hits", cache.stats.hits))
        lines.append(_line("budline_cache_misses", cache.stats.misses))
    return "\n".join(lines) + "\n"


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(request: Request, session: SessionDep, now: NowDep) -> str:
    """Prometheus text. Admin token required unless api.metrics_public is set for a private scrape network."""
    state = request.app.state
    if not state.settings.api.metrics_public:
        principal = get_principal(request, session, now)
        if not principal.is_admin:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "metrics are for admins")
    return render(session, now, getattr(state, "requests", None), getattr(state, "cache", None))
