"""Data access for sites, experiments, events and results."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

from sqlalchemy import select, text, update
from sqlalchemy.orm import sessionmaker

from openframe.db import (
    AppliedChange,
    Event,
    ExperimentRow,
    ExperimentVersion,
    FindingRow,
    MessageRow,
    Site,
    Snapshot,
)
from openframe.schemas.ops import Experiment, ExperimentStatus

if TYPE_CHECKING:
    from openframe.browser.crawler import CrawlResult
    from openframe.schemas.events import Envelope


class StoreError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def utcnow() -> datetime:
    return datetime.now(UTC)


def normalize_origin(value: str, *, allow_http: bool = False) -> str:
    parts = urlsplit(value)
    if not parts.scheme or not parts.hostname:
        raise StoreError(400, f"not a valid origin: {value}")
    local = parts.hostname in ("localhost", "127.0.0.1")
    if parts.scheme not in ("http", "https") or (parts.scheme == "http" and not (local or allow_http)):
        raise StoreError(400, f"origin must use https (http is allowed only for localhost): {value}")
    return f"{parts.scheme}://{parts.netloc}"


@dataclass
class SiteInfo:
    id: str
    name: str
    origins: list[str]


@dataclass
class CollectedEvent:
    type: Literal["exposure", "goal", "error"]
    ts: int
    exp: str | None = None
    variant: str | None = None
    goal: str | None = None
    cv: int | None = None
    ep: int | None = None
    p: float | None = None
    detail: str | None = None
    url: str | None = None


class Store:
    def __init__(self, sessions: sessionmaker, *, exposure_grace_seconds: int = 120) -> None:
        self.sessions = sessions
        self.grace = timedelta(seconds=exposure_grace_seconds)

    # ---- sites ----------------------------------------------------------------------------------

    def site(self, site_id: str) -> SiteInfo | None:
        with self.sessions() as s:
            row = s.get(Site, site_id)
            return row and SiteInfo(row.id, row.name, list(row.origins))

    def site_count(self) -> int:
        with self.sessions() as s:
            return s.scalar(text("SELECT COUNT(*) FROM sites")) or 0

    def save_site(
        self, *, name: str, origins: list[str], site_id: str | None = None, allow_http: bool = False
    ) -> SiteInfo:
        """allow_http: for sites that are only analyzed. Events (which need https) come later, if ever."""
        name = name.strip()
        if not name or len(name) > 200:
            raise StoreError(400, "name is required (max 200 characters)")
        if not 1 <= len(origins) <= 10:
            raise StoreError(400, "give 1 to 10 origins")
        site_id = site_id or f"site_{secrets.token_hex(6)}"
        if not all(c.isalnum() or c in "_-" for c in site_id) or len(site_id) > 64:
            raise StoreError(400, "invalid site id")
        normalized = list(dict.fromkeys(normalize_origin(o, allow_http=allow_http) for o in origins))
        with self.sessions.begin() as s:
            row = s.get(Site, site_id)
            if row is None:
                s.add(Site(id=site_id, name=name, origins=normalized))
            else:
                row.name, row.origins = name, normalized
        return SiteInfo(site_id, name, normalized)

    # ---- experiments ----------------------------------------------------------------------------

    def save_experiment(self, site_id: str, data: object) -> ExperimentRow:
        """Validates and saves an experiment. Every change creates a new version; a change to the
        traffic split also starts a new allocation epoch. The mode can never change."""
        exp = Experiment.model_validate(data)
        definition = exp.model_dump(mode="json", exclude_none=True)
        now = utcnow()
        with self.sessions.begin() as s:
            if s.get(Site, site_id) is None:
                raise StoreError(404, "unknown site")
            row = s.get(ExperimentRow, (site_id, exp.id), with_for_update=True)
            if row is None:
                row = ExperimentRow(
                    site_id=site_id,
                    id=exp.id,
                    mode=exp.mode,
                    status=exp.status,
                    version=1,
                    epoch=1,
                    definition=definition,
                    updated_at=now,
                )
                s.add(row)
            else:
                if row.mode != exp.mode:
                    raise StoreError(409, f"experiment {exp.id} is a {row.mode} experiment; its mode can't be changed")
                if row.definition == definition:
                    return row
                old_weights = Experiment.model_validate(row.definition).weights()
                s.execute(
                    update(ExperimentVersion)
                    .where(
                        ExperimentVersion.site_id == site_id,
                        ExperimentVersion.experiment_id == exp.id,
                        ExperimentVersion.version == row.version,
                    )
                    .values(valid_to=now)
                )
                row.version += 1
                if old_weights != exp.weights():
                    row.epoch += 1
                row.status, row.definition, row.updated_at = exp.status, definition, now
            s.flush()
            s.add(
                ExperimentVersion(
                    site_id=site_id,
                    experiment_id=exp.id,
                    version=row.version,
                    epoch=row.epoch,
                    status=exp.status,
                    definition=definition,
                    valid_from=now,
                )
            )
        return row

    def set_status(self, site_id: str, experiment_id: str, status: ExperimentStatus) -> ExperimentRow:
        with self.sessions() as s:
            row = s.get(ExperimentRow, (site_id, experiment_id))
            if row is None:
                raise StoreError(404, "unknown experiment")
            definition = dict(row.definition)
        definition["status"] = status
        return self.save_experiment(site_id, definition)

    def experiments(self, site_id: str) -> list[ExperimentRow]:
        with self.sessions() as s:
            return list(
                s.scalars(select(ExperimentRow).where(ExperimentRow.site_id == site_id).order_by(ExperimentRow.id))
            )

    def snippet_config(self, site_id: str) -> list[dict]:
        """What the snippet gets: live, real-mode experiments only, with version and epoch."""
        with self.sessions() as s:
            rows = s.scalars(
                select(ExperimentRow)
                .where(ExperimentRow.site_id == site_id, ExperimentRow.mode == "real", ExperimentRow.status == "live")
                .order_by(ExperimentRow.id)
            )
            return [{**r.definition, "version": r.version, "epoch": r.epoch} for r in rows]

    # ---- applied changes: approved changes the snippet applies for every visitor -----------------

    def applied_config(self, site_id: str) -> list[dict]:
        """What the snippet gets: the site's active applied changes, oldest first."""
        return [{"id": c.id, "pages": c.pages, "ops": c.ops} for c in self.applied_changes(site_id)]

    def applied_changes(self, site_id: str) -> list[AppliedChange]:
        with self.sessions() as s:
            rows = s.scalars(
                select(AppliedChange)
                .where(AppliedChange.site_id == site_id, AppliedChange.removed_at.is_(None))
                .order_by(AppliedChange.created_at, AppliedChange.id)
            ).all()
            for r in rows:
                s.expunge(r)
            return list(rows)

    def apply_change(
        self, *, site_id: str, pages: list[str], ops: list[dict], variant_id: str, project_id: str, summary: str = ""
    ) -> str:
        Experiment.model_validate(  # the same validation as any variant the snippet runs
            {
                "id": "applied",
                "name": "applied change",
                "mode": "real",
                "status": "live",
                "pages": pages,
                "variants": [{"id": "control", "weight": 50, "ops": []}, {"id": "v", "weight": 50, "ops": ops}],
                "goals": [{"id": "g", "type": "pageview", "path": pages[0]}],
                "primary_goal": "g",
            }
        )
        change_id = f"chg_{secrets.token_hex(5)}"
        with self.sessions.begin() as s:
            if s.get(Site, site_id) is None:
                raise StoreError(404, f"unknown site {site_id}")
            s.add(
                AppliedChange(
                    id=change_id,
                    site_id=site_id,
                    pages=pages,
                    ops=ops,
                    variant_id=variant_id,
                    project_id=project_id,
                    summary=summary[:500],
                )
            )
        return change_id

    def remove_applied(self, site_id: str) -> int:
        """Puts the site's original pages back. Returns how many changes were removed."""
        with self.sessions.begin() as s:
            result = s.execute(
                update(AppliedChange)
                .where(AppliedChange.site_id == site_id, AppliedChange.removed_at.is_(None))
                .values(removed_at=text("now()"))
            )
            return result.rowcount or 0  # type: ignore[attr-defined]

    def applied_changed_at(self, site_id: str) -> datetime | None:
        """When the site's applied changes last changed (one added or removed), by the database clock."""
        with self.sessions() as s:
            return s.scalar(
                text(
                    "SELECT max(greatest(created_at, coalesce(removed_at, created_at))) FROM applied_changes"
                    " WHERE site_id = :site"
                ),
                {"site": site_id},
            )

    # ---- events ---------------------------------------------------------------------------------

    def insert_snippet_events(self, site_id: str, visitor_id: str, events: list[CollectedEvent]) -> tuple[int, int]:
        """Stores events that pass the ingestion checks; returns (stored, dropped).

        An event about an experiment is kept only if it names a real-mode experiment version that
        was live when the event arrived (with a grace period for the snippet's config cache), and a
        variant and goal that version actually had. Errors without an experiment are kept.
        """
        now = utcnow()
        keep: list[Event] = []
        with self.sessions.begin() as s:
            real = {
                r.id
                for r in s.scalars(
                    select(ExperimentRow).where(ExperimentRow.site_id == site_id, ExperimentRow.mode == "real")
                )
            }
            versions: dict[tuple[str, int], ExperimentVersion | None] = {}
            for e in events:
                if e.exp is None:
                    if e.type == "error":
                        keep.append(self._event_row(site_id, visitor_id, e, now))
                    continue
                if e.exp not in real or e.cv is None:
                    continue
                key = (e.exp, e.cv)
                if key not in versions:
                    versions[key] = s.get(ExperimentVersion, (site_id, e.exp, e.cv))
                v = versions[key]
                if v is None or v.status != "live" or v.valid_from > now:
                    continue
                if v.valid_to is not None and now > v.valid_to + self.grace:
                    continue
                definition = v.definition
                if e.variant not in {x["id"] for x in definition["variants"]}:
                    continue
                if e.type == "goal" and e.goal not in {g["id"] for g in definition["goals"]}:
                    continue
                if e.type == "exposure" and (
                    e.ep is None or not 1 <= e.ep <= v.epoch or e.p is None or not 0 < e.p <= 1
                ):
                    continue
                keep.append(self._event_row(site_id, visitor_id, e, now))
            s.add_all(keep)
        return len(keep), len(events) - len(keep)

    @staticmethod
    def _event_row(site_id: str, visitor_id: str, e: CollectedEvent, now: datetime) -> Event:
        return Event(
            site_id=site_id,
            visitor_id=visitor_id,
            type=e.type,
            experiment_id=e.exp,
            variant_id=e.variant,
            goal_id=e.goal,
            config_version=e.cv,
            epoch=e.ep,
            assign_prob=e.p,
            detail=e.detail,
            url=e.url,
            client_ts=e.ts,
            received_at=now,
        )

    # ---- results --------------------------------------------------------------------------------

    _RESULTS_SQL = text(
        """
        WITH exposed AS (
          -- a visitor's assignment epoch is the one recorded on their first exposure
          SELECT DISTINCT ON (visitor_id) visitor_id, variant_id, epoch
          FROM events
          WHERE site_id = :site AND experiment_id = :exp AND type = 'exposure'
          ORDER BY visitor_id, id
        ),
        converted AS (
          SELECT DISTINCT visitor_id, variant_id FROM events
          WHERE site_id = :site AND experiment_id = :exp AND type = 'goal' AND goal_id = :goal
        ),
        errors AS (
          SELECT variant_id, COUNT(*) AS n FROM events
          WHERE site_id = :site AND experiment_id = :exp AND type = 'error'
          GROUP BY variant_id
        )
        SELECT e.epoch, e.variant_id AS variant,
               COUNT(*) AS visitors,
               COUNT(c.visitor_id) AS conversions,
               COALESCE(MAX(er.n), 0) AS errors
        FROM exposed e
        LEFT JOIN converted c ON c.visitor_id = e.visitor_id AND c.variant_id = e.variant_id
        LEFT JOIN errors er ON er.variant_id = e.variant_id
        GROUP BY e.epoch, e.variant_id
        ORDER BY e.epoch, e.variant_id
        """
    )

    def results(self, site_id: str) -> list[dict]:
        """Counts per variant, overall and per allocation epoch. No statistics yet: those belong to
        the Analyst and must account for the epochs (see the blueprint)."""
        out = []
        with self.sessions() as s:
            for row in s.scalars(
                select(ExperimentRow).where(ExperimentRow.site_id == site_id).order_by(ExperimentRow.id)
            ):
                exp = Experiment.model_validate(row.definition)
                rows = (
                    s.execute(self._RESULTS_SQL, {"site": site_id, "exp": exp.id, "goal": exp.primary_goal})
                    .mappings()
                    .all()
                )
                totals = {v.id: {"visitors": 0, "conversions": 0, "errors": 0} for v in exp.variants}
                epochs: dict[int, dict] = {}
                for r in rows:
                    if r["variant"] not in totals:
                        continue
                    t = totals[r["variant"]]
                    t["visitors"] += r["visitors"]
                    t["conversions"] += r["conversions"]
                    t["errors"] = r["errors"]
                    epochs.setdefault(r["epoch"], {})[r["variant"]] = {
                        "visitors": r["visitors"],
                        "conversions": r["conversions"],
                    }
                out.append(
                    {
                        "experiment": exp.id,
                        "name": exp.name,
                        "mode": row.mode,
                        "status": row.status,
                        "version": row.version,
                        "epoch": row.epoch,
                        "primary_goal": exp.primary_goal,
                        "variants": [
                            {
                                "variant": vid,
                                **t,
                                "conversion_rate": t["conversions"] / t["visitors"] if t["visitors"] else 0.0,
                            }
                            for vid, t in totals.items()
                        ],
                        "epochs": [{"epoch": ep, "variants": v} for ep, v in sorted(epochs.items())],
                    }
                )
        return out


# ---- snapshots, findings and messages (Milestone 2) ------------------------------------------------


class ScanStore:
    """Storage for the Scout's snapshots, the validator's decisions and the agents' messages."""

    def __init__(self, sessions: sessionmaker, data_dir: Path) -> None:
        self.sessions = sessions
        self.data_dir = data_dir

    def save_snapshot(self, snapshot_id: str, crawl: CrawlResult, site_id: str | None = None) -> None:
        folder = self.data_dir / "snapshots" / snapshot_id
        folder.mkdir(parents=True, exist_ok=True)
        shots = []
        for shot in crawl.screenshots:
            path = folder / f"{shot.viewport}.png"
            path.write_bytes(shot.png)
            shots.append(
                {
                    "id": shot.id,
                    "viewport": shot.viewport,
                    "width": shot.width,
                    "height": shot.height,
                    "path": str(path),
                }
            )
        with self.sessions.begin() as s:
            s.add(
                Snapshot(
                    id=snapshot_id,
                    site_id=site_id,
                    url=crawl.url,
                    final_url=crawl.final_url,
                    status=crawl.status,
                    html=crawl.html,
                    text=crawl.text,
                    metrics=crawl.metrics,
                    elements=crawl.elements,
                    screenshots=shots,
                    blocked=[{"url": b.url, "reason": b.reason} for b in crawl.blocked],
                    request_count=crawl.request_count,
                    duration_ms=crawl.duration_ms,
                )
            )

    def save_finding(
        self,
        snapshot_id: str,
        finding: dict,
        *,
        attempt: int,
        status: str,
        checks: list[dict],
        reasons: list[str],
        confidence: dict | None = None,
    ) -> None:
        with self.sessions.begin() as s:
            s.add(
                FindingRow(
                    snapshot_id=snapshot_id,
                    id=str(finding.get("id")),
                    attempt=attempt,
                    status=status,
                    data=finding,
                    confidence=confidence,
                    checks=checks,
                    reasons=reasons,
                )
            )

    def save_messages(self, envelopes: list[Envelope]) -> None:
        with self.sessions.begin() as s:
            for env in envelopes:
                s.add(
                    MessageRow(
                        id=env.id,
                        type=env.type,
                        producer=env.producer,
                        to=env.to,
                        project_id=env.project_id,
                        task_id=env.task_id,
                        correlation_id=env.correlation_id,
                        payload=env.payload,
                        created_at=env.created_at,
                    )
                )

    def snapshot(self, snapshot_id: str) -> Snapshot | None:
        with self.sessions() as s:
            return s.get(Snapshot, snapshot_id)

    def findings(self, snapshot_id: str) -> list[FindingRow]:
        with self.sessions() as s:
            return list(
                s.scalars(
                    select(FindingRow)
                    .where(FindingRow.snapshot_id == snapshot_id)
                    .order_by(FindingRow.id, FindingRow.attempt)
                )
            )

    def messages(self, project_id: str) -> list[MessageRow]:
        with self.sessions() as s:
            return list(
                s.scalars(select(MessageRow).where(MessageRow.project_id == project_id).order_by(MessageRow.created_at))
            )


# ---- analysis and simulation (Milestones 5 and 6) ---------------------------------------------------


@dataclass
class AnalysisInput:
    epochs: list  # list[openframe.stats.EpochData]
    errors: dict[str, int]
    exposures: dict[str, int]
    started_at: datetime
    mode: str
    status: str


def analysis_input(store: Store, site_id: str, experiment_id: str) -> AnalysisInput:
    """Counts per allocation epoch, with the split that was planned in that epoch, for the Analyst."""
    from openframe.stats import Counts, EpochData

    with store.sessions() as s:
        row = s.get(ExperimentRow, (site_id, experiment_id))
        if row is None:
            raise StoreError(404, "unknown experiment")
        versions = s.scalars(
            select(ExperimentVersion)
            .where(ExperimentVersion.site_id == site_id, ExperimentVersion.experiment_id == experiment_id)
            .order_by(ExperimentVersion.version)
        ).all()
        planned: dict[int, dict[str, float]] = {}
        for v in versions:  # the last version of each epoch holds that epoch's split
            planned[v.epoch] = {x["id"]: x["weight"] for x in v.definition["variants"]}
        started_at = min((v.valid_from for v in versions if v.status == "live"), default=row.updated_at)
        primary = row.definition["primary_goal"]
        rows = s.execute(Store._RESULTS_SQL, {"site": site_id, "exp": experiment_id, "goal": primary}).mappings().all()
        errors = dict(
            s.execute(
                text(
                    "SELECT variant_id, COUNT(*) FROM events WHERE site_id = :site AND experiment_id = :exp AND type = 'error' GROUP BY variant_id"
                ),
                {"site": site_id, "exp": experiment_id},
            ).all()
        )
    by_epoch: dict[int, dict[str, Counts]] = {}
    for r in rows:
        by_epoch.setdefault(r["epoch"], {})[r["variant"]] = Counts(r["visitors"], r["conversions"])
    epochs = [
        EpochData(e, planned.get(e, planned[max(planned)]), by_epoch.get(e, {}))
        for e in sorted(set(planned) | set(by_epoch))
    ]
    epochs = [e for e in epochs if sum(c.visitors for c in e.counts.values()) > 0] or epochs[-1:]
    exposures: dict[str, int] = {}
    for e in epochs:
        for v, c in e.counts.items():
            exposures[v] = exposures.get(v, 0) + c.visitors
    return AnalysisInput(
        epochs, {k: int(v) for k, v in errors.items() if k}, exposures, started_at, row.mode, row.status
    )


def insert_simulated_events(
    store: Store, site_id: str, experiment_id: str, events: list[tuple[str, CollectedEvent]]
) -> int:
    """The only way simulated traffic enters the database. Refuses anything but a live simulation
    experiment, so simulated conversions can never land in a real experiment's statistics."""
    with store.sessions.begin() as s:
        row = s.get(ExperimentRow, (site_id, experiment_id))
        if row is None or row.mode != "simulation":
            raise StoreError(409, "simulated events are only accepted for simulation experiments")
        if row.status != "live":
            return 0
        now = utcnow()
        s.add_all(Store._event_row(site_id, vid, e, now) for vid, e in events)
    return len(events)
