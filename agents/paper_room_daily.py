"""Opt-in daily CPU refits for an existing observer, independent of the rule book."""
from dataclasses import dataclass
from functools import lru_cache
import json

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, validate_candles
from agents.paper_room_advisors import Advisory, HISTORY, TRAIN_BARS, train

DAY_MS = 86_400_000
DAY_BARS = DAY_MS // INTERVAL_MS


@lru_cache(maxsize=36)
def _fit_window(encoded):
    # The full input is the key. A changed candle must not reuse a fit for
    # the same time, even after restoring a different local database.
    return train(json.loads(encoded))


@dataclass(frozen=True)
class DailyModels:
    seed: str

    @classmethod
    def from_history(cls, rows):
        validate_candles(rows, min_bars=TRAIN_BARS)
        return cls(json.dumps(rows[-TRAIN_BARS:],sort_keys=True,allow_nan=False))

    def bind(self, history):
        """Fit only closed windows ending strictly before their first forecast."""
        validate_candles(history, min_bars=HISTORY)
        seed = json.loads(self.seed)
        cutoff = seed[-1]["timestamp_ms"]
        offset = (cutoff - history[0]["timestamp_ms"]) // INTERVAL_MS
        if not 0 <= offset < HISTORY-1 or history[:offset+1] != seed[-offset-1:]:
            raise ValueError("UNMATCHED_HISTORY")
        combined = seed + history[offset+1:]
        # A signal exactly 24h from cutoff still belongs to the original panel.
        last = (len(combined) - TRAIN_BARS - 1) // DAY_BARS
        panels = [_fit_window(self.seed)]
        for day in range(1,last+1):
            start = day * DAY_BARS
            window = combined[start:start+TRAIN_BARS]
            panels.append(_fit_window(json.dumps(window,sort_keys=True,allow_nan=False)))
        return _DailyReview(cutoff, tuple(panels))


@dataclass(frozen=True)
class _DailyReview:
    cutoff: int
    panels: tuple

    @property
    def active(self):
        return self.panels[-1]

    def discuss(self, window, proposal, risk_veto):
        # Used for both prospective journal replay and retrospective review.
        distance = window[-1]["timestamp_ms"] - self.cutoff
        day = (distance - 1) // DAY_MS
        if not 0 <= day < len(self.panels):
            raise ValueError("OUTSIDE_DAILY_PANEL")
        return self.panels[day].discuss(window, proposal, risk_veto)

    @property
    def training_sha256(self):
        # A retrospective spanning multiple fits has no single training hash.
        return self.active.training_sha256 if len(self.panels) == 1 else None

    def review(self, history, meeting):
        discussion = self.discuss(history[-HISTORY:], meeting["verdict"],
                                  meeting["analysis"]["commander"]["risk_veto"])
        return {"status":"OBSERVATION_ONLY", "used_for_book":False, "discussion":discussion,
                "model_inference_performed":any(v["probabilities"] is not None for v in discussion["votes"]),
                "daily_fits":len(self.panels)}


def load_advisory(rows, daily):
    return (DailyModels if daily else Advisory).from_history(rows)
