"""Which specialists run for an alert. This is the orchestrator's routing decision."""

SPECIALISTS = ("provider", "change", "capacity")


def route_specialists(state) -> list[str]:
    """Return the nodes to run next. Plugged into the graph in app/graph.py as the edge after "orchestrate".

    state["triage"]   facts the tools found about this alert (see graph.triage)
    state["requested"] the specialists the orchestrator model asked for
    Returning ["decide"] skips every specialist.
    """
    signals = state["triage"]

    if not signals["enough_data"]:           # IP2: no metrics for the hour, so do not guess
        return ["decide"]
    if signals["provider_incidents"]:        # IP3: an outside provider outranks our own changes
        return ["provider"]

    wanted = set(state.get("requested", []))  # the model's choice, then the floor the signals require
    if signals["changes"]:                   # IP4: a deployment or config change is a candidate cause
        wanted.add("change")
    if signals["memory_leak"] or signals["load_saturation"]:   # IP7, IP8
        wanted.add("capacity")
    return [name for name in SPECIALISTS if name in wanted] or ["decide"]
