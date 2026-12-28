"""Optional helper to import the golden dataset file into a customer's project (no fake evals)."""
from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.orm import Session

from app.db.models import Dataset, DatasetCase


def import_golden_dataset_file(
    db: Session,
    *,
    customer_id: str,
    project_id: str,
    path: str | Path,
    name: str = "golden-support",
    version: str = "v1",
    description: str = "Imported from golden dataset JSON file",
) -> Dataset:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    existing = (
        db.query(Dataset)
        .filter_by(customer_id=customer_id, project_id=project_id, name=name, version=version)
        .first()
    )
    if existing:
        return existing

    dataset = Dataset(
        customer_id=customer_id,
        project_id=project_id,
        name=name,
        version=version,
        description=description,
    )
    db.add(dataset)
    db.flush()

    for item in raw:
        db.add(
            DatasetCase(
                dataset_id=dataset.id,
                test_id=item["test_id"],
                question=item["question"],
                expected_answer=item.get("expected_answer"),
                reference_context=item.get("reference_context"),
                expected_behavior=item.get("expected_behavior"),
                category=item.get("category"),
                evaluation_criteria=item.get("evaluation_criteria"),
                is_safety_critical=bool(item.get("is_safety_critical", False)),
            )
        )
    db.commit()
    db.refresh(dataset)
    return dataset
