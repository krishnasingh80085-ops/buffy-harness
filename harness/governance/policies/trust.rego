# Rego mirror of harness/governance/trust.py.
#
# OPA is optional: the harness always decides locally and never depends on a reachable OPA.
# This policy exists so the same tiers can be evaluated centrally (or audited) when the
# compose `opa` service is running with this directory mounted at /policies.
#
#   curl -s -X POST http://127.0.0.1:8181/v1/data/harness/trust/decision \
#     -d '{"input":{"action_class":"notify","tier":"propose","approvals":0,"score":0.0}}'

package harness.trust

default tier := "observe"

# Only a tier that has been earned by observed approvals/successes may act without a human.
tier := "act-freely" if {
	input.tier == "act-freely"
	input.approvals >= 5
	input.score >= 0.9
}

tier := "act-with-approval" if {
	input.tier == "act-with-approval"
	input.approvals >= 2
}

tier := "propose" if {
	input.tier == "propose"
}

tier := "observe" if {
	input.tier == "observe"
}

# Approval is required for anything below full autonomy.
requires_approval if {
	tier != "act-freely"
}

decision := {
	"tier": tier,
	"requires_approval": requires_approval,
	"reason": concat(", ", [sprintf("action_class=%v", [input.action_class]), sprintf("tier=%v", [tier])]),
}
