"""Scripted extraction and review of the transport scenario's initial instruction."""

INTENT = {
    "requirements": [
        {
            "id": "request",
            "description": "The first owner asks the assistant to arrange transport.",
            "steps": [
                {"id": "ask", "kind": "owner_message", "role": "actor", "owner_id": "owner-1"}
            ],
        }
    ]
}
COVERAGE = [
    {
        "requirement_id": "request",
        "status": "covered",
        "reason": "The first owner has a transport request.",
        "evidence_path": "/owners/0/request",
    }
]
ACCEPTED = {"accepted": True, "issues": [], "requirements": COVERAGE}
