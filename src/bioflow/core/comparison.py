"""Compare declared results without inferring significance or ranking methods."""

from decimal import Decimal, localcontext
from typing import Annotated

from pydantic import Field, StrictBool, ValidationError, model_validator

from .models import CellLabel, Spec


class Effect(Spec):
    effect: Decimal = Field(max_digits=40, decimal_places=20, allow_inf_nan=False)
    significant: StrictBool | None = None


class Comparison(Spec):
    samples: list[CellLabel] = Field(min_length=1)
    contrast: list[CellLabel] = Field(min_length=2, max_length=2)
    background: CellLabel
    annotation: CellLabel
    statistic: CellLabel
    results: dict[Annotated[str, Field(min_length=1, max_length=160)], Effect] = Field(
        max_length=20000
    )

    @model_validator(mode="after")
    def distinct(self):
        if len(self.samples) != len(set(self.samples)):
            raise ValueError("samples")
        if len(set(self.contrast)) != 2:
            raise ValueError("contrast")
        return self


def _status(value):
    if value is None:
        return "missing"
    if value.significant is None:
        return "unknown"
    return "significant" if value.significant else "not_significant"


def compare(left, right):
    reasons = set()
    models = []
    for source in (left, right):
        if not isinstance(source, dict):
            reasons.add("missing_declaration")
            continue
        try:
            model = Comparison.model_validate(source)
            if len(model.results) != len(source["results"]):
                reasons.add("duplicate_key")
            models.append(model)
        except ValidationError as error:
            for detail in error.errors():
                reasons.add(str(detail["loc"][0]) if detail["loc"] else "invalid_declaration")
    if reasons:
        return {"comparable": False, "reasons": sorted(reasons)}
    a, b = models
    if set(a.samples) != set(b.samples):
        reasons.add("samples")
    for field in ("contrast", "background", "annotation", "statistic"):
        if getattr(a, field) != getattr(b, field):
            reasons.add(field)
    if reasons:
        return {"comparable": False, "reasons": sorted(reasons)}
    x, y = a.results, b.results
    effects = []
    for key in sorted(x.keys() | y.keys()):
        row = {"id": key, "left": _status(x.get(key)), "right": _status(y.get(key))}
        if key in x and key in y:
            old, new = x[key].effect, y[key].effect
            with localcontext() as ctx:
                ctx.prec = 45
                row.update(delta=str(new - old), direction_changed=old.compare(0) != new.compare(0))
        effects.append(row)
    return {
        "comparable": True,
        "only_left": sorted(x.keys() - y.keys()),
        "only_right": sorted(y.keys() - x.keys()),
        "effects": effects,
    }
