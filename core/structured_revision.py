"""Select a newly validated output; checkpointed old outputs are not a repair."""
from copy import deepcopy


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
    confirmed = set()
    for message in messages:
        call_id = getattr(message, "tool_call_id", None)
        if call_id not in calls or getattr(message, "status", "success") == "error":
            continue
        content = getattr(message, "content", "")
        if isinstance(content, list):
            content = "\n".join(str(block.get("text", "")) for block in content if isinstance(block, dict))
        # ToolStrategy reports schema failures with a success transport status
        # but an Error: content prefix. They must not validate a cached result.
        if not str(content).lstrip().lower().startswith("error:"):
            confirmed.add(call_id)
    return [(call_id, deepcopy(calls[call_id])) for call_id in order
            if call_id in confirmed and isinstance(calls[call_id], dict)]


def fresh_structured_output(messages, prior_output_ids):
    for call_id, arguments in reversed(confirmed_structured_outputs(messages)):
        if call_id not in prior_output_ids:
            return arguments
    return None
