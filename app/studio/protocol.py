"""Pass only the selected experiment's protocol to each model turn."""


def execution_plan(plan):
    doc = dict(plan) if isinstance(plan, dict) else plan.model_dump(mode="json", exclude_none=True)
    candidates = doc.pop("experiment_candidates", [])
    for candidate in candidates:
        if candidate["candidate_id"] == doc.get("selected_experiment_id"):
            for field in ("configuration", "model"):
                if field in candidate:
                    doc[field] = candidate[field]
    return doc
