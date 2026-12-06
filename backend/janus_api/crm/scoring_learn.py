"""The learned lead score: a logistic regression fitted on the company's own won and lost leads.

Pure Python on purpose (a company has hundreds or a few thousand outcomes a year, and the model
must be explainable): each feature is a plain fact about a lead (has a phone, came from IndiaMART,
replied on WhatsApp twice), standardised, and the model is a weight per feature. Its accuracy is
measured on one lead in four held back from fitting (AUC, and the win rate in each grade band);
the model that scores leads is then fitted on all of them.

Nothing is learned without enough history: at least MIN_WON won and MIN_LOST lost leads in the
last 12 months, otherwise the result says how many there are.
"""

import math
from dataclasses import dataclass
from typing import Any

from janus_api.crm.scoring_rules import Contribution, LeadFacts, source_word

MIN_WON = 30
MIN_LOST = 30
MAX_ROWS = 3000  # the most recent outcomes; older ones add little and cost time
MIN_SOURCE_LEADS = 5  # a source seen less often has no weight of its own
L2 = 1.0
ITERATIONS = 25


@dataclass
class Example:
    facts: LeadFacts
    won: bool


def features(facts: LeadFacts, signals: list[str]) -> dict[str, float]:
    """Every feature a lead may have; absent means 0."""
    out: dict[str, float] = {
        "has_phone": float(facts.has_phone),
        "has_email": float(facts.has_email),
        "has_company": float(facts.has_company),
        "has_requirement": float(len(facts.requirement.strip()) >= 10),
        "lost_before": float(facts.lost_before),
        f"source:{facts.source.lower()}": 1.0,
    }
    for key in signals:
        n = facts.signals.get(key, 0)
        if n:
            out[f"signal:{key}"] = math.log1p(n)
    return out


def feature_label(name: str, signal_labels: dict[str, str]) -> str:
    if name.startswith("source:"):
        return f"Came from {source_word(name.split(':', 1)[1])}"
    if name.startswith("signal:"):
        key = name.split(":", 1)[1]
        return signal_labels.get(key, key.replace("_", " "))
    return {
        "has_phone": "Has a phone number",
        "has_email": "Has an email address",
        "has_company": "Company name given",
        "has_requirement": "Wrote what they need",
        "lost_before": "Lost this customer before",
    }.get(name, name.replace("_", " "))


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Solves a·x = b (a symmetric positive definite, small) by Gaussian elimination."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        m[col], m[pivot] = m[pivot], m[col]
        p = m[col][col]
        if abs(p) < 1e-12:
            continue
        for r in range(col + 1, n):
            f = m[r][col] / p
            if f:
                row, top = m[r], m[col]
                for c in range(col, n + 1):
                    row[c] -= f * top[c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        p = m[r][r]
        if abs(p) < 1e-12:
            continue
        x[r] = (m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))) / p
    return x


def fit(rows: list[list[float]], ys: list[int]) -> tuple[float, list[float]]:
    """L2-regularised logistic regression by Newton's method; the intercept is not penalised."""
    d = len(rows[0]) if rows else 0
    w = [0.0] * (d + 1)  # w[0] is the intercept
    for _ in range(ITERATIONS):
        grad = [0.0] * (d + 1)
        hess = [[0.0] * (d + 1) for _ in range(d + 1)]
        for x, y in zip(rows, ys, strict=True):
            xi = [1.0, *x]
            p = _sigmoid(sum(wj * xj for wj, xj in zip(w, xi, strict=True)))
            err = p - y
            s = p * (1 - p)
            for j in range(d + 1):
                if xi[j] == 0.0:
                    continue
                grad[j] += err * xi[j]
                sx = s * xi[j]
                hj = hess[j]
                for k in range(j, d + 1):
                    if xi[k] != 0.0:
                        hj[k] += sx * xi[k]
        for j in range(1, d + 1):
            grad[j] += L2 * w[j]
            hess[j][j] += L2
        hess[0][0] += 1e-6
        for j in range(d + 1):
            for k in range(j):
                hess[j][k] = hess[k][j]
        step = _solve(hess, grad)
        w = [wj - sj for wj, sj in zip(w, step, strict=True)]
        if max((abs(s) for s in step), default=0.0) < 1e-6:
            break
    return w[0], w[1:]


def auc(scores: list[float], ys: list[int]) -> float | None:
    """Chance a won lead scores above a lost one (ties count half); None without both."""
    pos = [s for s, y in zip(scores, ys, strict=True) if y]
    neg = [s for s, y in zip(scores, ys, strict=True) if not y]
    if not pos or not neg:
        return None
    wins = 0.0
    for p in pos:
        for n in neg:
            wins += 1.0 if p > n else 0.5 if p == n else 0.0
    return wins / (len(pos) * len(neg))


@dataclass
class Model:
    names: list[str]
    mean: list[float]
    std: list[float]
    intercept: float
    coef: list[float]

    def to_json(self) -> dict[str, Any]:
        return {
            "names": self.names,
            "mean": self.mean,
            "std": self.std,
            "intercept": self.intercept,
            "coef": self.coef,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> "Model | None":
        try:
            return cls(
                names=[str(n) for n in raw["names"]],
                mean=[float(v) for v in raw["mean"]],
                std=[float(v) for v in raw["std"]],
                intercept=float(raw["intercept"]),
                coef=[float(v) for v in raw["coef"]],
            )
        except (KeyError, TypeError, ValueError):
            return None

    def _z(self, feats: dict[str, float]) -> list[float]:
        return [
            (feats.get(n, 0.0) - m) / s
            for n, m, s in zip(self.names, self.mean, self.std, strict=True)
        ]

    def probability(self, feats: dict[str, float]) -> float:
        z = self._z(feats)
        return _sigmoid(self.intercept + sum(c * v for c, v in zip(self.coef, z, strict=True)))

    def explain(
        self, feats: dict[str, float], signal_labels: dict[str, str]
    ) -> tuple[int, list[Contribution]]:
        """The learned score 0-100 and what moved it: each feature's pull compared with the
        average lead, in approximate score points."""
        z = self._z(feats)
        p = self.probability(feats)
        slope = 100.0 * p * (1.0 - p)
        parts = []
        for name, c, v in zip(self.names, self.coef, z, strict=True):
            pull = c * v * slope
            if abs(pull) >= 0.5:
                parts.append(
                    Contribution(
                        f"learned:{name}", feature_label(name, signal_labels), round(pull, 1)
                    )
                )
        return int(round(p * 100)), parts


def _columns(examples: list[Example], signals: list[str]) -> list[str]:
    counts: dict[str, int] = {}
    for ex in examples:
        for name, value in features(ex.facts, signals).items():
            if value:
                counts[name] = counts.get(name, 0) + 1
    names = []
    for name, n in sorted(counts.items()):
        if name.startswith("source:") and n < MIN_SOURCE_LEADS:
            continue
        if n == len(examples):
            continue  # every lead has it: it tells nothing apart
        names.append(name)
    return names


def _matrix(
    examples: list[Example], names: list[str], signals: list[str]
) -> tuple[list[list[float]], list[float], list[float]]:
    raw = [[features(ex.facts, signals).get(n, 0.0) for n in names] for ex in examples]
    k = len(raw) or 1
    mean = [sum(r[j] for r in raw) / k for j in range(len(names))]
    std = [math.sqrt(sum((r[j] - mean[j]) ** 2 for r in raw) / k) or 1.0 for j in range(len(names))]
    z = [[(r[j] - mean[j]) / std[j] for j in range(len(names))] for r in raw]
    return z, mean, std


def _train(examples: list[Example], signals: list[str]) -> Model:
    names = _columns(examples, signals)
    z, mean, std = _matrix(examples, names, signals)
    intercept, coef = fit(z, [int(ex.won) for ex in examples])
    return Model(names, mean, std, intercept, coef)


@dataclass
class Learned:
    status: str  # ready | not_enough
    won: int
    lost: int
    model: Model | None
    metrics: dict[str, Any]


def learn(
    examples: list[Example],
    signals: list[str],
    signal_labels: dict[str, str],
    hot_at: int,
    warm_at: int,
) -> Learned:
    won = sum(1 for ex in examples if ex.won)
    lost = len(examples) - won
    if won < MIN_WON or lost < MIN_LOST:
        return Learned("not_enough", won, lost, None, {"minWon": MIN_WON, "minLost": MIN_LOST})
    examples = sorted(examples, key=lambda ex: ex.facts.created_at, reverse=True)[:MAX_ROWS]
    held = [ex for ex in examples if ex.facts.lead_id % 4 == 0]
    train = [ex for ex in examples if ex.facts.lead_id % 4 != 0]
    metrics: dict[str, Any] = {"trainedOn": len(examples), "heldOut": len(held)}
    if held and train and any(ex.won for ex in train) and any(not ex.won for ex in train):
        trial = _train(train, signals)
        scores = [trial.probability(features(ex.facts, signals)) * 100 for ex in held]
        ys = [int(ex.won) for ex in held]
        value = auc(scores, ys)
        metrics["auc"] = round(value, 3) if value is not None else None
        bands = []
        for grade, low, high in (
            ("hot", hot_at, 101),
            ("warm", warm_at, hot_at),
            ("cold", -1, warm_at),
        ):
            inside = [y for s, y in zip(scores, ys, strict=True) if low <= round(s) < high]
            bands.append(
                {
                    "grade": grade,
                    "leads": len(inside),
                    "winRate": round(sum(inside) / len(inside), 3) if inside else None,
                }
            )
        metrics["bands"] = bands
    model = _train(examples, signals)
    # The factors: weight per standard deviation (how strongly it moves the odds), and for yes/no
    # facts the plain win rates with and without it, so the direction is easy to trust.
    factors = []
    for name, c in zip(model.names, model.coef, strict=True):
        item: dict[str, Any] = {
            "key": name,
            "label": feature_label(name, signal_labels),
            "direction": "up" if c > 0 else "down",
            "weight": round(c, 3),
        }
        has = [ex.won for ex in examples if features(ex.facts, signals).get(name, 0.0) > 0]
        hasnt = [ex.won for ex in examples if features(ex.facts, signals).get(name, 0.0) == 0]
        item["withRate"] = round(sum(has) / len(has), 3) if has else None
        item["withoutRate"] = round(sum(hasnt) / len(hasnt), 3) if hasnt else None
        item["leads"] = len(has)
        factors.append(item)
    factors.sort(key=lambda f: -abs(float(f["weight"])))
    metrics["factors"] = factors[:10]
    metrics["baseRate"] = round(won / (won + lost), 3)
    return Learned("ready", won, lost, model, metrics)
