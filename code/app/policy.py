"""The incident policy as code: which cause wins, which fix follows, who must approve."""

FIX_FOR = {  # IP10
    "DEPLOY_REGRESSION": "rollback",
    "CONFIG_CHANGE": "revert_config",
    "MEMORY_LEAK": "restart",
    "LOAD_SATURATION": "scale_up",
    "EXTERNAL_PROVIDER": "escalate",
    "INSUFFICIENT_EVIDENCE": "escalate",
}
NEEDS_APPROVAL = {"rollback", "revert_config", "restart"}   # IP11
CHANGE_CODES = ("DEPLOY_REGRESSION", "CONFIG_CHANGE")
SECTION_FOR = {"EXTERNAL_PROVIDER": ["IP3"], "DEPLOY_REGRESSION": ["IP5"], "CONFIG_CHANGE": ["IP5"],
               "MEMORY_LEAK": ["IP7"], "LOAD_SATURATION": ["IP8"]}
ACTION_FOR = {"rollback": "Roll back {ref} on {service}", "revert_config": "Revert {ref} on {service}",
              "restart": "Restart {service}", "scale_up": "Scale up {service}"}


def next_step(decision: str, reason: str, service: str, ref: str | None, enough_data: bool) -> str:
    """What a person has to do now, as the policy words it. The model has no say in this."""
    if not enough_data:                        # IP2
        return f"Ask the service team to restore monitoring for {service}: most of the hour before the alert has no metrics."
    if reason == "EXTERNAL_PROVIDER":          # IP3
        return f"Open a ticket with the vendor, {ref}. Do not roll back or restart our own services."
    if reason == "INSUFFICIENT_EVIDENCE":      # IP9
        return f"No supported cause was found for {service}: the on-call engineer needs to investigate further."
    if decision == "escalate":                 # IP10: the usual fix is not in the allowed fixes table
        return f"{FIX_FOR[reason]} is not an allowed fix for {service}: the on-call engineer needs to choose another."
    action = ACTION_FOR[decision].format(ref=ref, service=service)
    return action + (" once the on-call engineer approves it." if decision in NEEDS_APPROVAL else ".")   # IP11


def cause_key(cause: dict) -> str:
    return f"{cause['reason_code']}:{cause['ref'] or ''}:{cause['service']}"   # unique, even for one provider on two services


def eligible(findings: list[dict]) -> list[dict]:
    """The causes the policy allows, best first. Several can tie; the orchestrator model then picks one."""
    candidates = [c for f in findings for c in f["candidates"]]

    def best(codes, order):
        found = [c for c in candidates if c["reason_code"] in codes]
        if not found:
            return []
        lowest = min(order(c) for c in found)
        return [c for c in found if order(c) == lowest]

    return (best(("EXTERNAL_PROVIDER",), lambda c: c["at"])                    # IP3 first
            or best(CHANGE_CODES, lambda c: c["onset"])                         # IP4-IP6: the earliest failure
            or best(("MEMORY_LEAK",), lambda c: 0)                              # IP7
            or best(("LOAD_SATURATION",), lambda c: 0))                         # IP8


def build_result(case_id: str, run_id: str, alert: dict, cause: dict | None, enough_data: bool,
                 allowed_fixes: list[str], summary: str = "") -> dict:
    """cause=None means nothing explains the alert (IP9, or IP2 when the metrics are missing)."""
    reason = cause["reason_code"] if cause else "INSUFFICIENT_EVIDENCE"
    decision = FIX_FOR[reason]
    if decision != "escalate" and decision not in allowed_fixes:   # only fixes allowed for that service
        decision = "escalate"
    service = cause["service"] if cause else None
    ref = cause["ref"] if cause else None
    is_change = bool(cause) and reason in CHANGE_CODES

    sections = list(SECTION_FOR.get(reason, ["IP9" if enough_data else "IP2"]))
    if is_change and service != alert["service"]:
        sections.append("IP6")
    citations = [alert["alert_id"]] + ([ref] if is_change else []) + [f"runbooks/{service or alert['service']}"] + sections

    timeline = [{"at": alert["fired_at"], "event": f"Alert {alert['alert_id']} fired on {alert['service']}",
                 "ref": alert["alert_id"]}]
    if cause and cause["at"]:
        timeline.append({"at": cause["at"], "event": f"{reason} on {service}", "ref": ref})
    if cause and cause["onset"]:
        timeline.append({"at": cause["onset"], "event": f"Errors or latency went abnormal on {service}", "ref": service})

    return {
        "case_id": case_id,
        "decision": decision,
        "reason_code": reason,
        "amount": None,
        "citations": citations,
        "needs_human": decision in NEEDS_APPROVAL,
        "trace_id": run_id,
        "root_cause_service": service,
        "root_cause_ref": ref,
        "fix_target": None if decision == "escalate" else ref if decision in ("rollback", "revert_config") else service,
        "timeline": sorted(timeline, key=lambda event: event["at"]),
        "summary": summary,
        "next_step": next_step(decision, reason, service or alert["service"], ref, enough_data),
    }
