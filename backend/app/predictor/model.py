"""The trained model, as plain numbers: logistic regression scored in pure Python.

Training (`train.py`) uses scikit-learn, which is a dev-only dependency. It writes the
learned numbers to `model_v1.json`. The server only needs this file and ~10 lines of
arithmetic:

    z     = bias + Σ weight_i × (x_i − mean_i) / std_i
    score = 1 / (1 + e^(−z))             (the "sigmoid": squashes z into 0..1)

`score` is the model's estimate of P(the owner would approve). Each term
weight_i × (x_i − mean_i) / std_i is that feature's push up or down, so "why did it
auto-approve?" has an exact answer (`contributions`).
"""

import json
import math
from dataclasses import dataclass
from pathlib import Path

from app.predictor.features import FEATURE_NAMES, Facts, featurize

DEFAULT_MODEL_PATH = Path(__file__).with_name("model_v1.json")


class ModelFileError(ValueError):
    pass


@dataclass(frozen=True)
class LinearModel:
    version: str
    feature_names: tuple[str, ...]
    mean: tuple[float, ...]
    std: tuple[float, ...]
    weights: tuple[float, ...]
    bias: float
    # The lowest threshold the owner may choose: picked on validation data so that precision
    # (share of auto-approvals the owner would also have approved) is at least the target.
    min_threshold: float
    card: dict  # how it was trained and how well it did (shown in the dashboard)

    def _z_terms(self, feats: dict[str, float]) -> list[float]:
        cols = zip(self.feature_names, self.mean, self.std, self.weights, strict=True)
        return [w * (feats[n] - m) / s for n, m, s, w in cols]

    def score(self, facts: Facts) -> float:
        z = self.bias + sum(self._z_terms(featurize(facts)))
        # Written so that neither branch can overflow math.exp for large |z|.
        if z >= 0:
            return 1 / (1 + math.exp(-z))
        e = math.exp(z)
        return e / (1 + e)

    def contributions(self, facts: Facts) -> dict[str, float]:
        """Each feature's push on z, largest first (positive = towards approving)."""
        terms = zip(self.feature_names, self._z_terms(featurize(facts)), strict=True)
        return dict(sorted(terms, key=lambda kv: -abs(kv[1])))

    @classmethod
    def from_json(cls, data: dict) -> "LinearModel":
        names = tuple(data["feature_names"])
        if names != FEATURE_NAMES:
            # A model trained on different features would apply weights to the wrong inputs.
            raise ModelFileError("model features don't match this code's FEATURE_NAMES")
        n = len(names)
        mean, std, weights = (tuple(float(v) for v in data[k]) for k in ("mean", "std", "weights"))
        if not (len(mean) == len(std) == len(weights) == n) or any(s <= 0 for s in std):
            raise ModelFileError("model file is malformed")
        threshold = float(data["min_threshold"])
        if not 0.5 <= threshold < 1:
            raise ModelFileError("min_threshold must be in [0.5, 1)")
        return cls(
            version=str(data["version"]),
            feature_names=names,
            mean=mean,
            std=std,
            weights=weights,
            bias=float(data["bias"]),
            min_threshold=threshold,
            card=dict(data.get("card", {})),
        )

    @classmethod
    def load(cls, path: Path = DEFAULT_MODEL_PATH) -> "LinearModel":
        return cls.from_json(json.loads(Path(path).read_text(encoding="utf-8")))
