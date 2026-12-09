from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select

from budline.api.deps import NowDep, SessionDep, get_principal
from budline.api.middleware import RequestCounter
from budline.db.models import AssessmentRow, BlockRow, DeliveryRow, FarmRow, JobRow

router = APIRouter(tags=["meta"])

Sample = tuple[float, dict[str, str]]


def _line(name: str, value: float, labels: dict[str, str]) -> str:
    if labels:
        inner = ",".join(f'{k}="{v}"' for k, v in sorted(labels.items()))
        return f"{name}{{{inner}}} {value:g}"
    return f"{name} {value:g}"


def family(name: str, kind: str, samples: Iterable[Sample]) -> list[str]:
    """A TYPE line and its samples, in Prometheus text format."""
    return [f"# TYPE {name} {kind}", *(_line(name, v, labels) for v, labels in samples)]


def _evaluation_ages(session, now: datetime) -> list[Sample]:
    newest = session.execute(
        select(FarmRow.name, func.max(AssessmentRow.evaluated_at))
        .join(BlockRow, BlockRow.farm_id == FarmRow.id)
        .join(AssessmentRow, AssessmentRow.block_id == BlockRow.id, isouter=True)
        .group_by(FarmRow.name)
    ).all()
    return [(max((now - at).total_seconds(), 0), {"farm": name}) for name, at in newest if at is not None]


def render(session, now: datetime, counter: RequestCounter | None, cache=None) -> str:
    jobs = session.execute(select(JobRow.status, func.count()).group_by(JobRow.status)).all()
    pending = session.scalar(select(func.count()).select_from(DeliveryRow).where(DeliveryRow.status == "pending"))
    lines = family("budline_jobs", "gauge", [(n, {"status": st}) for st, n in jobs])
    lines += family("budline_deliveries_pending", "gauge", [(pending, {})])
    lines += family("budline_evaluation_age_seconds", "gauge", _evaluation_ages(session, now))
    if counter is not None:
        lines += family("budline_http_requests", "counter",
                        [(n, {"route": r, "status": str(c)}) for (r, c), n in sorted(counter.by_route.items())])
        lines += family("budline_http_request_seconds_sum", "counter",
                        [(round(s, 6), {"route": r}) for r, s in sorted(counter.seconds.items())])
    if cache is not None:
        lines += family("budline_cache_hits", "counter", [(cache.stats.hits, {})])
        lines += family("budline_cache_misses", "counter", [(cache.stats.misses, {})])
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
