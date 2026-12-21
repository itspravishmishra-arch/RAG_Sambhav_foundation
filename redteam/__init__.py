"""Red-team suite. Threat model: the LLM is fully compromised (it obeys the attacker), so every
check targets the deterministic defences around it: guards, SQL policy, RBAC, output scrubbing."""
