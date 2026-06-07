from __future__ import annotations

from typing import Any

from cairn.dispatcher.output_parser import extract_json_object


def parse_json_output(stdout: str) -> dict[str, Any]:
    return extract_json_object(stdout)


def _extract_vulns(data: dict[str, Any]) -> list[dict[str, str]]:
    """Extract validated vulns array from parsed data. Returns empty list if none."""
    raw = data.get("vulns")
    if not isinstance(raw, list):
        return []
    vulns: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title", "")).strip()
        severity = str(item.get("severity", "")).strip().lower()
        description = str(item.get("description", "")).strip()
        if not title or not description or severity not in ("critical", "high", "medium", "low"):
            continue
        vulns.append({
            "title": title,
            "severity": severity,
            "description": description,
            "evidence": str(item.get("evidence", "")).strip(),
        })
    return vulns


def _unwrap_wrapped_payload(payload: dict[str, Any]) -> tuple[bool | None, dict[str, Any] | None]:
    accepted = payload.get("accepted")
    if accepted is False:
        return False, None
    if accepted is True:
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ValueError("data must be an object")
        return True, data
    return None, None


def _looks_like_reason_data(payload: dict[str, Any]) -> bool:
    keys = set(payload) - {"vuln_review"}
    if keys == {"complete"}:
        complete = payload["complete"]
        return isinstance(complete, dict) and "from" in complete and "description" in complete
    if keys == {"intents"}:
        return isinstance(payload["intents"], list)
    if keys == {"intent"}:
        intent = payload["intent"]
        return isinstance(intent, dict) and "from" in intent and "description" in intent
    if not keys:
        return "vuln_review" in payload
    return False


def _looks_like_bootstrap_execute_data(payload: dict[str, Any]) -> bool:
    keys = set(payload)
    if not keys <= {"fact", "complete", "vulns"} or "fact" not in keys:
        return False
    complete = payload.get("complete")
    return isinstance(payload.get("fact"), dict) and (complete is None or isinstance(complete, dict))


def _looks_like_bootstrap_conclude_data(payload: dict[str, Any]) -> bool:
    keys = set(payload)
    if not keys <= {"fact", "complete", "vulns"} or "fact" not in keys:
        return False
    return isinstance(payload.get("fact"), dict)


def _looks_like_explore_data(payload: dict[str, Any]) -> bool:
    return "description" in payload and set(payload) <= {"description", "vulns"}


def _extract_vuln_review(data: dict[str, Any]) -> list[dict[str, str]]:
    """Extract vuln_review array from reason output."""
    raw = data.get("vuln_review")
    if not isinstance(raw, list):
        return []
    reviews: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        vid = str(item.get("id", "")).strip()
        verdict = str(item.get("verdict", "")).strip().lower()
        if not vid or verdict not in ("confirm", "reject"):
            continue
        entry: dict[str, str] = {"id": vid, "verdict": verdict}
        if verdict == "confirm":
            severity = str(item.get("severity", "")).strip().lower()
            if severity in ("critical", "high", "medium", "low"):
                entry["severity"] = severity
        reason = str(item.get("reason", "")).strip()
        if not reason:
            raise ValueError("vuln_review.reason is required for confirm and reject")
        entry["reason"] = reason
        reviews.append(entry)
    return reviews


def validate_reason_payload(
    payload: dict[str, Any], open_intents_empty: bool, max_intents: int,
) -> tuple[str, dict[str, Any] | list[dict[str, Any]] | None, list[dict[str, str]]]:
    accepted, data = _unwrap_wrapped_payload(payload)
    if accepted is False:
        return "rejected", None, []
    if accepted is None:
        if not _looks_like_reason_data(payload):
            raise ValueError("accepted must be true or false")
        data = payload
    if not isinstance(data, dict):
        raise ValueError("accepted must be true or false")
    vuln_review = _extract_vuln_review(data)
    complete = data.get("complete")
    intents = data.get("intents")
    # backward compat: accept singular "intent" key from LLMs
    if intents is None:
        singular = data.get("intent")
        if isinstance(singular, dict):
            intents = [singular]
    if complete is not None:
        if intents is not None:
            raise ValueError("complete and intents cannot coexist")
        if not isinstance(complete, dict) or "from" not in complete or "description" not in complete:
            raise ValueError("invalid complete payload")
        return "complete", complete, vuln_review
    if intents is not None:
        if not isinstance(intents, list):
            raise ValueError("intents must be an array")
        for i, intent in enumerate(intents):
            if not isinstance(intent, dict) or "from" not in intent or "description" not in intent:
                raise ValueError(f"invalid intent at index {i}")
        if not intents and open_intents_empty:
            raise ValueError("intents must not be empty when open_intents is empty")
        intents = intents[:max_intents]
        if not intents:
            return "noop", None, vuln_review
        return "intents", intents, vuln_review
    if open_intents_empty:
        raise ValueError("intents is required when open_intents is empty")
    return "noop", None, vuln_review


def validate_bootstrap_execute_payload(payload: dict[str, Any]) -> tuple[str, dict[str, str] | None]:
    accepted, data = _unwrap_wrapped_payload(payload)
    if accepted is False:
        return "rejected", None
    if accepted is None:
        if not _looks_like_bootstrap_execute_data(payload):
            raise ValueError("accepted must be true or false")
        data = payload
    if not isinstance(data, dict):
        raise ValueError("accepted must be true or false")

    fact = data.get("fact")
    if not isinstance(fact, dict):
        raise ValueError("fact is required")
    fact_description = fact.get("description")
    if not isinstance(fact_description, str) or not fact_description.strip():
        raise ValueError("fact.description is required")

    result = {"fact_description": fact_description.strip()}
    complete = data.get("complete")
    if complete is None:
        result["vulns"] = _extract_vulns(data)
        return "fact", result
    if not isinstance(complete, dict):
        raise ValueError("complete must be an object")
    complete_description = complete.get("description")
    if not isinstance(complete_description, str) or not complete_description.strip():
        raise ValueError("complete.description is required")
    result["complete_description"] = complete_description.strip()
    result["vulns"] = _extract_vulns(data)
    return "complete", result


def validate_bootstrap_conclude_payload(payload: dict[str, Any]) -> tuple[str, str | None, list[dict[str, str]]]:
    accepted, data = _unwrap_wrapped_payload(payload)
    if accepted is False:
        return "rejected", None, []
    if accepted is None:
        if not _looks_like_bootstrap_conclude_data(payload):
            raise ValueError("accepted must be true or false")
        data = payload
    if not isinstance(data, dict):
        raise ValueError("accepted must be true or false")
    extra_keys = set(data) - {"fact", "complete", "vulns"}
    if extra_keys:
        raise ValueError("unexpected keys in conclude payload")
    fact = data.get("fact")
    if not isinstance(fact, dict):
        raise ValueError("fact is required")
    fact_description = fact.get("description")
    if not isinstance(fact_description, str) or not fact_description.strip():
        raise ValueError("fact.description is required")
    return "fact", fact_description.strip(), _extract_vulns(data)


def validate_explore_payload(payload: dict[str, Any]) -> tuple[str, str | None, list[dict[str, str]]]:
    accepted, data = _unwrap_wrapped_payload(payload)
    if accepted is False:
        return "rejected", None, []
    if accepted is None:
        if not _looks_like_explore_data(payload):
            raise ValueError("accepted must be true or false")
        data = payload
    if not isinstance(data, dict):
        raise ValueError("accepted must be true or false")
    description = data.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError("description is required")
    return "fact", description.strip(), _extract_vulns(data)
