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

from dataclasses import dataclass
from typing import Callable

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


@dataclass
class SyntheticLog:
    frame: pd.DataFrame  # user_id, state, band, hour, picked_up, t, true_propensity
    second_key: bool

    def expected_reward(self, frame: pd.DataFrame, hours: np.ndarray) -> np.ndarray:
        """E[reward] for each context if the action were `hours` (exact; E[u_user] = 0)."""
        out = np.full(len(frame), np.nan)
        states = frame["state"].to_numpy()
        bands = frame["band"].to_numpy()
        hours = np.asarray(hours)
        for i, (s, b, h) in enumerate(zip(states, bands, hours)):
            pos = int(h) - window_start(s)
            if 0 <= pos < WINDOW_LEN:
                row = BASE[STATES.index(s)]
                if self.second_key and b == "hi":
                    row = row[::-1]
                out[i] = row[pos]
        return out

    def true_value(self, frame: pd.DataFrame, policy: Callable[[pd.DataFrame], np.ndarray]) -> float:
        """The exact expected reward of a deterministic policy over the frame's contexts."""
        return float(np.nanmean(self.expected_reward(frame, policy(frame))))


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
    base = log.expected_reward(frame, frame["hour"].to_numpy())
    prob = np.clip(base + u[frame["user_id"].to_numpy()], 0.0, 1.0)
    frame["picked_up"] = (rng.random(len(frame)) < prob).astype(int)
    return log
