"""Fixed demo settings and strict validation of the control-panel parameters."""

from __future__ import annotations

from dataclasses import dataclass

NAMESPACE = "netscope"
DEPLOYMENT = "netscope-web"
HPA = "netscope-web-hpa"
EXPECTED_CONTEXT = "minikube"

# The HPA must return to this many replicas (min replicas of k8s/hpa.yaml).
BASELINE_REPLICAS = 1
# Finite timeouts: nothing in the demo waits indefinitely.
SCALE_DOWN_TIMEOUT_S = 600
BASELINE_TIMEOUT_S = 600
# Locust gets this long after --run-time to print its summary and exit.
LOCUST_EXIT_MARGIN_S = 30

HEALTH_PATH = "/api/v1/health"


@dataclass(frozen=True)
class Param:
    key: str
    label: str
    minimum: int
    maximum: int
    default: int
    unit: str


PARAMS: tuple[Param, ...] = (
    Param("users", "Simulated users", 1, 200, 50, "users"),
    Param("spawn_rate", "Spawn rate", 1, 20, 5, "users per second"),
    Param("duration", "Test duration", 30, 300, 120, "seconds"),
    Param("min_replicas", "Minimum web pods", 1, 10, 1, "pods"),
    Param("max_replicas", "Maximum web pods", 1, 10, 5, "pods"),
    Param("cpu_target", "HPA CPU target", 20, 100, 50, "percent"),
)
PARAM_BY_KEY = {p.key: p for p in PARAMS}

PRESETS: dict[str, dict[str, int]] = {
    "light": {"min_replicas": 1, "users": 20, "spawn_rate": 2, "duration": 90, "max_replicas": 3, "cpu_target": 50},
    "normal": {p.key: p.default for p in PARAMS},
    "heavy": {"min_replicas": 1, "users": 150, "spawn_rate": 15, "duration": 180, "max_replicas": 5, "cpu_target": 40},
}


class ValidationError(ValueError):
    """Raised with one message per invalid field."""

    def __init__(self, errors: dict[str, str]):
        self.errors = errors
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))


def defaults() -> dict[str, int]:
    return {p.key: p.default for p in PARAMS}


def describe() -> list[dict]:
    return [
        {
            "key": p.key,
            "label": p.label,
            "min": p.minimum,
            "max": p.maximum,
            "default": p.default,
            "unit": p.unit,
        }
        for p in PARAMS
    ]


def validate_params(raw: object) -> dict[str, int]:
    """Return a clean {key: int} dict or raise ValidationError.

    Strict on purpose: every parameter must be present, must be a whole number
    (JSON integer; booleans, floats, strings and null are rejected), and must lie
    inside the slider range. Unknown keys are rejected.
    """
    if not isinstance(raw, dict):
        raise ValidationError({"_": "Request body must be a JSON object."})
    errors: dict[str, str] = {}
    clean: dict[str, int] = {}
    for key in raw:
        if key not in PARAM_BY_KEY:
            errors[str(key)] = "Unknown parameter."
    for p in PARAMS:
        if p.key not in raw:
            if p.key == "min_replicas":  # optional: defaults to 1
                clean[p.key] = p.default
                continue
            errors[p.key] = "Missing."
            continue
        value = raw[p.key]
        if isinstance(value, bool) or not isinstance(value, int):
            errors[p.key] = f"{p.label} must be a whole number."
            continue
        if value < p.minimum or value > p.maximum:
            errors[p.key] = f"{p.label} must be between {p.minimum} and {p.maximum} {p.unit}."
            continue
        clean[p.key] = value
    if not errors and clean["min_replicas"] > clean["max_replicas"]:
        errors["min_replicas"] = "Minimum web pods cannot exceed maximum web pods."
    if errors:
        raise ValidationError(errors)
    return clean
