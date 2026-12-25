"""A seeded synthetic decision log with an exactly known policy value.

Three states, each with a six-hour window of allowed hours (the logger never tries an
hour outside it). The reward is Bernoulli with probability `base[state, band, position]`
plus a per-user effect `u_user` drawn symmetric around zero, so the expected reward of any
deterministic policy, conditional on the observed contexts, is exact (`true_value`).
Nothing here comes from a real log.

`second_key=True` makes the logger's hour shares and the reward both depend on a second
column (`band`): the case where a table keyed on state alone is biased.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pandas as pd

WINDOW_LEN = 6
STATES = ("S0", "S1", "S2")
BANDS = ("lo", "hi")
DEFAULT_SHARES = (0.25, 0.22, 0.18, 0.15, 0.12, 0.08)
# expected reward by window position, per state (rows) for the "lo" band
BASE = np.array(
    [
        [0.30, 0.40, 0.50, 0.65, 0.45, 0.35],
        [0.35, 0.55, 0.45, 0.40, 0.60, 0.30],
        [0.50, 0.40, 0.35, 0.45, 0.40, 0.70],
    ]
)


def window_start(state: str) -> int:
    return STATES.index(state) * WINDOW_LEN


def payoff_row(state: str, band: str, second_key: bool) -> np.ndarray:
    """Expected reward by window position. With `second_key`, the "hi" band's best hour moves and its level rises by 0.2."""
    row = BASE[STATES.index(state)]
    return np.roll(row, 2) + 0.2 if (second_key and band == "hi") else row


@dataclass
class SyntheticLog:
    frame: pd.DataFrame  # user_id, state, band, hour, picked_up, t, true_propensity
    second_key: bool

    def expected_value_of(self, frame: pd.DataFrame, hours: np.ndarray) -> np.ndarray:
        """E[reward] for each context if the action were `hours` (exact; E[u_user] = 0)."""
        out = np.full(len(frame), np.nan)
        states = frame["state"].to_numpy()
        bands = frame["band"].to_numpy()
        hours = np.asarray(hours)
        for i, (s, b, h) in enumerate(zip(states, bands, hours, strict=False)):
            pos = int(h) - window_start(s)
            if 0 <= pos < WINDOW_LEN:
                out[i] = payoff_row(s, b, self.second_key)[pos]
        return out

    def true_value(
        self, frame: pd.DataFrame, policy: Callable[[pd.DataFrame], np.ndarray]
    ) -> float:
        """The exact expected reward of a deterministic policy over the frame's contexts."""
        return float(np.nanmean(self.expected_value_of(frame, policy(frame))))


def make_log(
    n_users: int = 400,
    per_user: int = 8,
    seed: int = 0,
    user_effect: float = 0.1,
    second_key: bool = False,
    shares: tuple[float, ...] = DEFAULT_SHARES,
) -> SyntheticLog:
    """Draw a log. Row `i` of round `r` has time `t = r`, so the first rounds come first."""
    rng = np.random.default_rng(seed)
    shares_arr = np.asarray(shares, dtype=float)
    shares_arr = shares_arr / shares_arr.sum()
    user_state = rng.choice(len(STATES), size=n_users)
    user_band = rng.integers(0, len(BANDS), size=n_users)
    u = rng.choice([-user_effect, user_effect], size=n_users)
    rows = []
    for r in range(per_user):
        for uid in range(n_users):
            s, b = STATES[user_state[uid]], BANDS[user_band[uid]]
            p = shares_arr[::-1] if (second_key and b == "hi") else shares_arr
            pos = int(rng.choice(WINDOW_LEN, p=p))
            rows.append((uid, s, b, window_start(s) + pos, r, float(p[pos])))
    frame = pd.DataFrame(rows, columns=["user_id", "state", "band", "hour", "t", "true_propensity"])
    log = SyntheticLog(frame=frame, second_key=second_key)
    base = log.expected_value_of(frame, frame["hour"].to_numpy())
    prob = np.clip(base + u[frame["user_id"].to_numpy()], 0.0, 1.0)
    frame["picked_up"] = (rng.random(len(frame)) < prob).astype(int)
    return log


class KnownLogger:
    """The synthetic logger's true propensities, as a `PropensitySource` (known, not estimated)."""

    def __init__(
        self,
        second_key: bool = False,
        shares: tuple[float, ...] = DEFAULT_SHARES,
    ) -> None:
        s = np.asarray(shares, dtype=float)
        self.shares = s / s.sum()
        self.second_key = second_key

    def lookup(self, frame: pd.DataFrame, actions=None) -> tuple[np.ndarray, np.ndarray]:
        acts = frame["hour"].to_numpy() if actions is None else np.asarray(actions)
        out = np.full(len(frame), np.nan)
        for i, (s, b, h) in enumerate(
            zip(frame["state"].to_numpy(), frame["band"].to_numpy(), acts, strict=False)
        ):
            pos = int(h) - window_start(s)
            if 0 <= pos < WINDOW_LEN:
                row = self.shares[::-1] if (self.second_key and b == "hi") else self.shares
                out[i] = row[pos]
        return out, np.full(len(frame), 1e9)

    def has_context(self, frame: pd.DataFrame) -> np.ndarray:
        return frame["state"].isin(STATES).to_numpy()
