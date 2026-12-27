"""Active-learning false-positive classifier for compliance findings."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from app.ai.core.interfaces import IPredictiveModel


class ActiveLearningFPClassifier(IPredictiveModel):
    """Calibrated Laplace-smoothed false-positive estimator over review history.

    Learns from ``evaluation_findings`` rows where a human reviewer recorded
    ``human_verdict`` (``PASS`` = false positive on a ``FAIL``/``WARN`` finding,
    ``FAIL`` = confirmed true positive) and predicts ``p(false_positive)`` for
    new candidate issues.
    """

    MODEL_VERSION = "fp-laplace-v1"

    def __init__(self, *, threshold: float = 0.65, smoothing: float = 2.0) -> None:
        self._threshold = threshold
        self._smoothing = smoothing
        self._global_fp = 0
        self._global_total = 0
        self._bucket_counts: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])

    @staticmethod
    def extract_features(finding: dict[str, Any]) -> dict[str, Any]:
        """Normalize an evaluation finding or issue dict into classifier features."""
        snapshot = finding.get("rule_snapshot") or {}
        if not isinstance(snapshot, dict):
            snapshot = {}
        return {
            "rule_id": str(finding.get("rule_id") or snapshot.get("rule_id") or "unknown"),
            "ifc_class": str(
                finding.get("ifc_class")
                or snapshot.get("target_ifc_class")
                or "Unspecified"
            ),
            "rule_type": str(snapshot.get("rule_type") or "unknown"),
            "severity": str(snapshot.get("severity") or finding.get("severity") or "mandatory"),
            "extraction_method": str(snapshot.get("extraction_method") or "unknown"),
            "storey": str(finding.get("storey") or ""),
            "bimguard_verdict": str(finding.get("bimguard_verdict") or finding.get("status") or ""),
        }

    def fit(self, reviewed_findings: list[dict[str, Any]]) -> "ActiveLearningFPClassifier":
        """Train counts from reviewed ``evaluation_findings`` rows."""
        self._global_fp = 0
        self._global_total = 0
        self._bucket_counts.clear()

        for row in reviewed_findings:
            human = str(row.get("human_verdict") or "").strip().upper()
            bg = str(row.get("bimguard_verdict") or "").strip().upper()
            if human not in {"PASS", "FAIL"}:
                continue
            # A human PASS on a flagged (non-PASS) BIM-Guard verdict is a false positive.
            is_fp = 1 if (human == "PASS" and bg != "PASS") else 0
            feats = self.extract_features(row)
            key = (feats["rule_id"], feats["ifc_class"])
            self._global_fp += is_fp
            self._global_total += 1
            self._bucket_counts[key][0] += is_fp
            self._bucket_counts[key][1] += 1
        return self

    def predict(self, features: dict[str, Any]) -> dict[str, Any]:
        """Predict false-positive probability for a normalized feature dictionary."""
        key = (
            str(features.get("rule_id") or "unknown"),
            str(features.get("ifc_class") or "Unspecified"),
        )
        fp_count, total_count = self._bucket_counts.get(key, [0, 0])

        prior = (
            self._global_fp / self._global_total
            if self._global_total > 0
            else 0.15
        )
        # Beta-Binomial shrinkage toward the global prior.
        fp_prob = (fp_count + self._smoothing * prior) / (total_count + self._smoothing)
        fp_prob = round(min(max(fp_prob, 0.0), 1.0), 4)
        confidence = round(min(total_count / (total_count + self._smoothing), 1.0), 4)

        return {
            "fp_probability": fp_prob,
            "is_likely_false_positive": fp_prob >= self._threshold,
            "confidence": confidence,
            "model_version": self.MODEL_VERSION,
        }
