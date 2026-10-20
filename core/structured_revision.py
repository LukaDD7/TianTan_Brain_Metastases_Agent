"""Select a newly validated output; checkpointed old outputs are not a repair."""
from copy import deepcopy


def fresh_structured_output(messages, prior_output_ids):
    calls = {}
    order = []
    for message in messages:
        for call in getattr(message, "tool_calls", []) or []:
            if "Output" in call.get("name", "") and call.get("id") not in prior_output_ids:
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
    for call_id in reversed(order):
        if call_id in confirmed and isinstance(calls[call_id], dict):
            return deepcopy(calls[call_id])
    return None
