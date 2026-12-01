"""FastAPI adapter for the shuttle SMS drafting service.

All business logic lives in ``app.core``; this module only translates
HTTP <-> domain calls.  Run with::

    uvicorn app.main:app --host 0.0.0.0 --port 8000

then open http://localhost:8000/docs for the interactive demo.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse

from . import core
from .core import DomainError, Slot, SURROGATE_MAX, SURROGATE_MIN
from .schemas import (
    AppendResult,
    GroupIn,
    GroupsAppend,
    SendList,
    TrialCreate,
    TrialView,
)

app = FastAPI(
    title="Shuttle SMS Drafting Service",
    version="1.0.0",
    description=(
        "Draft English SMS updates for airport shuttle schedule changes. "
        "Submit one template with {shift} / {meeting_point} / {departure_time} "
        "placeholders and up to 8 appended-sentence slots (each with short "
        "rewrite candidates), plus the passenger groups' actual values and a "
        "unified segment limit (1 or 2). The service picks one shared wording "
        "with the fewest rewritten slots that keeps every group within the "
        "limit, counts GSM-7 / UTF-16 segments, lets you append groups later, "
        "and refuses the whole send list if any group overflows."
    ),
)

NO_SOLUTION = {422: {"description": "No feasible wording (or invalid request)"}}
SEND_LIST_REFUSED = {409: {"description": "Segment limit exceeded; whole send list refused"}}
NOT_FOUND = {404: {"description": "Trial not found"}}


@app.exception_handler(DomainError)
async def domain_error_handler(_: Request, exc: DomainError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.message, "code": exc.code, **exc.details},
    )


def _has_lone_surrogate(value: object) -> bool:
    if isinstance(value, str):
        return any(SURROGATE_MIN <= ord(ch) <= SURROGATE_MAX for ch in value)
    if isinstance(value, dict):
        return any(_has_lone_surrogate(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_has_lone_surrogate(v) for v in value)
    return False


def _field_path(loc: list) -> str:
    """Render a pydantic error loc (e.g. ``("body","groups",0,"id")``)
    in the same dotted/bracketed style used by the domain layer."""
    path = ""
    for piece in loc:
        if piece == "body":
            continue
        if isinstance(piece, int):
            path += f"[{piece}]"
        else:
            path = f"{path}.{piece}" if path else str(piece)
    return path


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    """Normalise 422 validation errors.

    Pydantic echoes the rejected input inside the error detail; when that
    input carries an isolated UTF-16 surrogate the default handler cannot
    UTF-8 encode the response and the request ends in a 500. Detect those
    cases and answer with the same ``invalid_text`` contract the domain
    layer uses; everything else keeps FastAPI's standard error shape.
    """
    offenders = [
        {"field": _field_path(list(error.get("loc", []))), "type": error.get("type", "unknown")}
        for error in exc.errors()
        if _has_lone_surrogate(error.get("input"))
    ]
    if offenders:
        return JSONResponse(
            status_code=422,
            content={
                "detail": (
                    "request contains isolated UTF-16 surrogate code unit(s); "
                    "fix the marked field(s) before resubmitting"
                ),
                "code": "invalid_text",
                "fields": offenders,
            },
        )
    return JSONResponse(status_code=422, content={"detail": exc.errors()})


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse(url="/docs")


@app.get("/health", tags=["meta"])
def health() -> dict:
    return {"status": "ok"}


@app.post(
    "/trials",
    status_code=201,
    response_model=TrialView,
    responses=NO_SOLUTION,
    tags=["drafting"],
    summary="Create a trial draft (试稿)",
)
def create_trial(body: TrialCreate) -> dict:
    """Solve one shared wording for all groups and store the trial.

    Returns the chosen wording (fewest rewritten slots) together with each
    group's composed message, encoding and segment count.  Responds 422
    ``no_solution`` when no wording keeps every group within the limit.
    """
    slots = [Slot(name=s.name, default=s.default, alternatives=tuple(s.alternatives)) for s in body.slots]
    groups = [{"id": g.id, "values": dict(g.values)} for g in body.groups]
    return core.create_trial(
        template=body.template,
        slots=slots,
        segment_limit=body.segment_limit,
        groups=groups,
    )


@app.get(
    "/trials/{trial_id}",
    response_model=TrialView,
    responses=NOT_FOUND,
    tags=["drafting"],
    summary="Inspect a trial draft",
)
def get_trial(trial_id: str) -> dict:
    """Return the trial with its frozen wording and current per-group results."""
    return core.get_trial_view(trial_id)


@app.post(
    "/trials/{trial_id}/groups",
    status_code=201,
    response_model=AppendResult,
    responses={**NOT_FOUND, 409: {"description": "Group id already exists"}},
    tags=["drafting"],
    summary="Append passenger groups (补录)",
)
def append_groups(trial_id: str, body: GroupsAppend) -> dict:
    """Add groups after the trial. Each added group is measured against the
    trial's frozen wording; the ``within_limit`` flag warns about overflow,
    which is enforced when the send list is requested."""
    groups: list[GroupIn] = body.groups
    return core.append_groups(
        trial_id,
        [{"id": g.id, "values": dict(g.values)} for g in groups],
    )


@app.get(
    "/trials/{trial_id}/send-list",
    response_model=SendList,
    responses={**NOT_FOUND, **SEND_LIST_REFUSED},
    tags=["sending"],
    summary="Build the send list (待发清单)",
)
def get_send_list(trial_id: str) -> dict:
    """Generate message bodies and segment counts for all current groups
    using the trial's frozen wording.  If any group exceeds the segment
    limit the whole list is refused with 409 and the offending group ids.
    """
    return core.get_send_list(trial_id)
