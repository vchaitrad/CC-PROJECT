from dataclasses import dataclass


@dataclass
class AdmissionResult:
    decision: str
    reason: str
    risk: str
    slack: float


class AdmissionController:
    def __init__(self, high_risk_threshold=0.20,
                 medium_risk_threshold=0.10):
        self.high_risk_threshold = float(high_risk_threshold)
        self.medium_risk_threshold = float(medium_risk_threshold)

        if not (
            0 <= self.medium_risk_threshold
            <= self.high_risk_threshold <= 1
        ):
            raise ValueError("Invalid risk probability thresholds.")

    def decide(
        self, p50, p90, deadline, now,
        requested_cpu, requested_mem,
        available_cpu, available_mem,
        slack_override=None, risk_probability=None,
        quantile_runtime=None,
        marginal_risk=None, marginal_threshold=None
    ):
        if marginal_threshold is not None:
            threshold = float(marginal_threshold)
            if not 0 <= threshold <= 1:
                raise ValueError("Marginal risk threshold must be in [0, 1].")
        available_runtime = (
            float(deadline) - float(now)
            if slack_override is None
            else float(slack_override)
        )

        if risk_probability is None:
            risk = (
                "HIGH" if float(p90) > available_runtime
                else "MEDIUM"
                if float(p90) > 0.8 * available_runtime
                else "LOW"
            )
        else:
            probability = float(risk_probability)
            if not 0 <= probability <= 1:
                raise ValueError("Risk probability must be in [0, 1].")

            risk = (
                "HIGH"
                if probability >= self.high_risk_threshold
                else "MEDIUM"
                if probability >= self.medium_risk_threshold
                else "LOW"
            )

        # Equation (4): sigma = available runtime - selected runtime quantile.
        # Reject when the selected quantile cannot fit before the deadline.
        if quantile_runtime is not None:
            eq4_slack = available_runtime - float(quantile_runtime)
            if eq4_slack < 0:
                return AdmissionResult(
                    "REJECT",
                    "Equation 4 slack is negative at the selected runtime quantile",
                    risk,
                    eq4_slack
                )
        else:
            eq4_slack = available_runtime

        if float(p50) > available_runtime:
            return AdmissionResult(
                "REJECT",
                "P50 runtime exceeds available runtime",
                risk,
                eq4_slack
            )

        if (
            float(requested_cpu) > float(available_cpu)
            or float(requested_mem) > float(available_mem)
        ):
            return AdmissionResult(
                "DEFER", "Insufficient resources", risk,
                eq4_slack
            )

        # Marginal-risk admission: a candidate is deferred when the extra
        # miss probability it imposes on already admitted work is too high.
        if (
            marginal_threshold is not None
            and marginal_risk is not None
            and float(marginal_risk) > threshold
        ):
            return AdmissionResult(
                "DEFER", "Marginal risk exceeds threshold", risk,
                eq4_slack
            )

        return AdmissionResult(
            "ADMIT",
            "Resources feasible and selected runtime quantile fits",
            risk,
            eq4_slack
        )
