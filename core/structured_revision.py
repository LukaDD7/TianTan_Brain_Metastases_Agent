"""Select a newly validated output; checkpointed old outputs are not a repair."""
from copy import deepcopy


def structured_output_acknowledgement_error(content, status="success"):
    if status == "error":
        return str(content) or "Output tool status=error"
    if isinstance(content, list):
        content = "\n".join(str(block.get("text", "")) for block in content if isinstance(block, dict))
    content = str(content)
    normalized = content.casefold()
    if normalized.lstrip().startswith("returning structured response"):
        return None
    if "error:" in normalized or "failed" in normalized:
        return content
    return None


def confirmed_structured_outputs(messages):
    """Return schema Output arguments with a successful tool acknowledgement.

    ``stream_mode='values'`` may emit the model turn before the ToolStrategy
    tool has executed. Arguments alone are therefore not validated output,
    even for an initial pass. Reuse the same identity and error checks as the
    revision path rather than treating raw tool arguments as a fresh repair.
    """
    calls = {}
    order = []
    for message in messages:
        for call in getattr(message, "tool_calls", []) or []:
            if "Output" in call.get("name", ""):
                calls[call["id"]] = call.get("args")
                order.append(call["id"])
    acknowledgements = {}
    for message in messages:
        call_id = getattr(message, "tool_call_id", None)
        if call_id not in calls:
            continue
        content = getattr(message, "content", "")
        acknowledgements[call_id] = structured_output_acknowledgement_error(
            content, getattr(message, "status", "success"))
    return [(call_id, deepcopy(calls[call_id])) for call_id in order
            if call_id in acknowledgements and acknowledgements[call_id] is None
            and isinstance(calls[call_id], dict)]


def fresh_structured_output(messages, prior_output_ids):
    for call_id, arguments in reversed(confirmed_structured_outputs(messages)):
        if call_id not in prior_output_ids:
            return arguments
    return None
