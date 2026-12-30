"""Research-only six-chart S1 decisions; deliberately no execution or P&L.

Fixed contracts, synchronous closed bars and 5/5 are conservative research
defaults. Only CE entry is enabled. Opposite six-chart + closed directional
confirmation is the proposed mirror for normal CE exit. Protective/account
rules belong to an execution adapter; a ready decision is NOT an order/fill.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from math import isfinite

from signal_engine import MoodTracker, detect_live_mood
from s1_research_zones import Bar, CausalZoneTracker, ChartEvidence, MINUTE, ZoneConfig

ROLES = ("NIFTY_INDEX", "SENSEX_INDEX", "NIFTY_CE", "SENSEX_CE", "NIFTY_PE", "SENSEX_PE")
INDICES, CALLS, PUTS = ROLES[:2], ROLES[2:4], ROLES[4:]


@dataclass(frozen=True)
class ChartSpec:
    role: str
    instrument_id: str
    tick_size: float
    provenance: str
    strike: float | None = None
    expiry: date | None = None

    def __post_init__(self):
        if self.role not in ROLES or not self.instrument_id:
            raise ValueError("unknown chart role or empty instrument ID")
        if not isfinite(self.tick_size) or self.tick_size <= 0:
            raise ValueError("invalid tick size / price precision")
        if self.provenance not in ("real", "fixture", "synthetic", "proxy"):
            raise ValueError("explicit data provenance required")
        if self.role not in INDICES:
            if self.strike is None or not isfinite(self.strike) or self.strike <= 0:
                raise ValueError("option chart requires a positive strike")
            if not isinstance(self.expiry, date):
                raise ValueError("option chart requires an expiry date")
        elif self.strike is not None or self.expiry is not None:
            raise ValueError("index chart cannot have an option strike/expiry")


@dataclass(frozen=True)
class EngineConfig:
    zone: ZoneConfig = field(default_factory=ZoneConfig)
    entry_start: time = time(10, 0)
    entry_end: time = time(15, 0)
    max_lateness_seconds: float = 5.0
    both_index_zones: bool = False
    use_mood_veto: bool = False
    use_consolidation_veto: bool = False
    allow_nonreal: bool = False

    def __post_init__(self):
        if not time(9, 15) <= self.entry_start < self.entry_end <= time(15, 30):
            raise ValueError("invalid intraday entry window")
        if not isfinite(self.max_lateness_seconds) or self.max_lateness_seconds < 0:
            raise ValueError("lateness limit must be finite and nonnegative")


@dataclass(frozen=True)
class Decision:
    action: str
    as_of: datetime
    reason: str
    steps: tuple[bool, ...] = (False, False, False, False, False)
    evidence: tuple[tuple[str, ChartEvidence], ...] = ()
    decision_id: str | None = None
    earliest_execution_at: datetime | None = None
    confirmation: tuple[tuple[str, Bar], ...] = ()


@dataclass(frozen=True)
class PendingSetup:
    as_of: datetime
    direction: str
    action: str
    evidence: tuple[tuple[str, ChartEvidence], ...]


class SixChartS1:
    def __init__(self, chart_specs, config=None):
        self.config = config or EngineConfig()
        specs = list(chart_specs)
        if len(specs) != 6 or {s.role for s in specs} != set(ROLES):
            raise ValueError("exactly six distinct chart roles are required")
        if len({s.instrument_id for s in specs}) != 6:
            raise ValueError("six independent chart identities required")
        if not self.config.allow_nonreal and any(s.provenance != "real" for s in specs):
            raise ValueError("non-real streams require explicit fixture/proxy research opt-in")
        self.specs = {s.role: s for s in specs}
        self.trackers = {r: CausalZoneTracker(s.instrument_id, s.tick_size, self.config.zone)
                         for r, s in self.specs.items()}
        self.pending = None
        self.ready = None
        self.last_start = None
        self.last_observed_at = None
        self.held_contract_ids = ()
        self.position_filled_at = None
        self.index_history = []
        self.mood_tracker = MoodTracker()
        self.data_gap_while_holding = False

    @staticmethod
    def expected_direction(role, direction):
        if role in PUTS:
            return "bearish" if direction == "bullish" else "bullish"
        return direction

    def _blocked(self, observed_at, reason):
        self.pending = None
        if self.ready is not None and self.ready.action == "ENTRY_READY":
            self.ready = None
        if self.held_contract_ids:
            self.data_gap_while_holding = True
        # Do not pretend to close a held position because data failed.
        return Decision("BLOCKED_DATA", observed_at, reason)

    def _preflight(self, bars, observed_at):
        if observed_at.tzinfo is None:
            raise ValueError("observed_at must be timezone-aware")
        if observed_at.utcoffset() != timedelta(hours=5, minutes=30):
            raise ValueError("observed_at must use Asia/Kolkata offset")
        if self.last_observed_at is not None and observed_at < self.last_observed_at:
            return "observation_clock_moved_backwards"
        if set(bars) != set(ROLES):
            return "missing_or_extra_chart"
        if len({b.start for b in bars.values()}) != 1:
            return "unsynchronized_chart_minutes"
        for role in ROLES:
            b, spec = bars[role], self.specs[role]
            if b.instrument_id != spec.instrument_id:
                return f"contract_mismatch:{role}"
            if not b.complete:
                return f"forming_candle:{role}"
            if b.end > observed_at:
                return f"future_candle:{role}"
            if (observed_at - b.end).total_seconds() > self.config.max_lateness_seconds:
                return f"stale_candle:{role}"
            if not time(9, 15) <= b.start.time() < time(15, 30):
                return f"outside_session:{role}"
            if spec.expiry is not None and b.start.date() > spec.expiry:
                return f"expired_contract:{role}"
        start = bars[ROLES[0]].start
        if self.last_start is not None and start <= self.last_start:
            return "duplicate_or_out_of_order_frame"
        return None

    def _steps(self, evidence, direction):
        good_pattern = {r: e.direction == self.expected_direction(r, direction)
                        and e.pattern is not None for r, e in evidence.items()}
        at_zone = {r: good_pattern[r] and e.zone is not None
                   for r, e in evidence.items()}
        step1 = (all(at_zone[r] for r in INDICES) if self.config.both_index_zones
                 else any(at_zone[r] for r in INDICES))
        return (step1, all(good_pattern[r] for r in INDICES),
                all(at_zone[r] for r in CALLS), all(at_zone[r] for r in PUTS), False)

    def _optional_veto(self, evidence, direction, mood, *, exiting):
        # Entry-quality filters must never delay an already-required normal exit.
        if exiting:
            return None
        if self.config.use_mood_veto and mood.bias not in ("neutral", direction):
            return "optional_mood_veto"
        if self.config.use_consolidation_veto and any(e.consolidating for e in evidence.values()):
            return "optional_consolidation_veto"
        return None

    def feed(self, bars: dict[str, Bar], *, observed_at):
        error = self._preflight(bars, observed_at)
        if error:
            return self._blocked(observed_at, error)
        start = bars[ROLES[0]].start
        end = bars[ROLES[0]].end
        discontinuity = self.last_start is not None and (
            start.date() != self.last_start.date() or start != self.last_start + MINUTE)
        if discontinuity:
            self.pending = None
            if self.ready is not None and self.ready.action == "ENTRY_READY":
                self.ready = None
            for tracker in self.trackers.values():
                tracker.reset()
            self.index_history = []
            self.mood_tracker = MoodTracker()
            if self.held_contract_ids:
                self.data_gap_while_holding = True
        self.last_start, self.last_observed_at = start, observed_at
        evidence = {r: self.trackers[r].feed(bars[r], observed_at=observed_at) for r in ROLES}
        packed = tuple((r, evidence[r]) for r in ROLES)
        self.index_history.append(bars["NIFTY_INDEX"].ohlc)
        mood = detect_live_mood(self.index_history, _tracker=self.mood_tracker)

        if self.ready is not None:
            if self.ready.action == "EXIT_READY":
                return Decision("AWAITING_EXIT_FILL", observed_at,
                                "normal_exit_requested_but_no_fill_acknowledged", evidence=packed)
            # Entry fill must have been acknowledged before this next close.
            self.ready = None
            return Decision("ENTRY_EXPIRED", observed_at, "no_entry_fill_within_next_minute",
                            evidence=packed)

        exiting = bool(self.held_contract_ids)
        direction = "bearish" if exiting else "bullish"
        # The cutoff applies when a decision becomes knowable, not at the
        # opening timestamp of the candle which supplied that decision.
        window_open = self.config.entry_start <= observed_at.time() < self.config.entry_end
        if not exiting and not window_open:
            self.pending = None
            return Decision("NO_SETUP", observed_at, "outside_entry_window", evidence=packed)

        if self.pending is not None:
            pending, self.pending = self.pending, None
            same_next_minute = end == pending.as_of + MINUTE and start.date() == pending.as_of.date()
            continued = all(bars[r].direction == self.expected_direction(r, pending.direction)
                            for r in ROLES)
            zones_intact = all(
                e.zone is None or (
                    not e.zone.broken(bars[r])
                    and end - e.zone.created_at <= timedelta(minutes=self.config.zone.max_age_minutes)
                ) for r, e in pending.evidence)
            veto = self._optional_veto(evidence, pending.direction, mood, exiting=exiting)
            if same_next_minute and continued and zones_intact and veto is None:
                action = "EXIT_READY" if exiting else "ENTRY_READY"
                decision_id = f"{action}:{end.isoformat()}"
                self.ready = Decision(action, observed_at, "five_steps_passed",
                                      (True,) * 5, pending.evidence,
                                      decision_id, observed_at,
                                      tuple((r, bars[r]) for r in ROLES))
                return self.ready
            reason = ("confirmation_not_next_minute" if not same_next_minute else
                      "confirmation_direction_failed" if not continued else
                      "setup_zone_broken" if not zones_intact else veto)
            return Decision("CONFIRMATION_FAILED", observed_at, reason,
                            (True, True, True, True, False), pending.evidence)

        steps = self._steps(evidence, direction)
        veto = self._optional_veto(evidence, direction, mood, exiting=exiting)
        if all(steps[:4]) and veto is None:
            self.pending = PendingSetup(end, direction, "EXIT" if exiting else "ENTRY", packed)
            return Decision("AWAITING_CONFIRMATION", observed_at,
                            "four_steps_passed_wait_for_next_closed_candle", steps, packed)
        return Decision("NO_SETUP", observed_at, veto or "six_chart_setup_incomplete", steps, packed)

    def acknowledge_entry_fill(self, decision_id, *, filled_at, contract_ids):
        """External execution adapter only; does not model prices or approve cash."""
        if self.ready is None or self.ready.action != "ENTRY_READY" or self.ready.decision_id != decision_id:
            raise ValueError("no matching ready entry")
        if not self.ready.earliest_execution_at <= filled_at < self.ready.as_of + MINUTE:
            raise ValueError("entry fill is early or stale")
        ids = tuple(contract_ids)
        allowed = {self.specs[r].instrument_id for r in CALLS}
        if not ids or len(set(ids)) != len(ids) or not set(ids) <= allowed:
            raise ValueError("entry fill must identify one or both selected CE contracts")
        self.held_contract_ids, self.position_filled_at = ids, filled_at
        self.ready = None

    def acknowledge_exit_fill(self, decision_id, *, filled_at):
        if self.ready is None or self.ready.action != "EXIT_READY" or self.ready.decision_id != decision_id:
            raise ValueError("no matching ready exit")
        if filled_at < self.ready.earliest_execution_at:
            raise ValueError("exit fill cannot precede the completed confirmation")
        self.held_contract_ids = ()
        self.position_filled_at = None
        self.ready = None
        self.pending = None

    def acknowledge_protective_exit(self, *, filled_at):
        """An actual externally handled protective exit can flatten signal state."""
        if not self.held_contract_ids or filled_at < self.position_filled_at:
            raise ValueError("no held position or exit timestamp precedes entry")
        self.held_contract_ids = ()
        self.position_filled_at = None
        self.pending = self.ready = None
