"""Freeze operator requirements for the call's tool generation."""
from __future__ import annotations

from dataclasses import dataclass

from src.config.caller_verification import CallerVerificationConfig
from src.core.caller_identity import Requirement, VerificationPolicy


@dataclass(frozen=True, slots=True)
class CallerRules:
    enabled: bool
    default: Requirement
    agents: tuple[tuple[str, Requirement], ...]
    tools: tuple[tuple[str, Requirement], ...]
    ttl_seconds: int
    challenge_seconds: int
    allow_preference_enrollment: bool
    revision: str

    @classmethod
    def compile(cls, raw) -> CallerRules:
        doc = CallerVerificationConfig.model_validate(raw)

        def entries(items):
            return tuple((key, Requirement[value.upper()]) for key, value in items.items())

        return cls(doc.enabled, Requirement[doc.default.upper()], entries(doc.agents), entries(doc.tools),
                   doc.ttl_seconds, doc.challenge_seconds, doc.allow_preference_enrollment, doc.revision())

    @property
    def has_requirements(self):
        return self.default is not Requirement.NONE or bool(self.agents or self.tools)

    def policy(self, agent: str, name: str) -> VerificationPolicy:
        return VerificationPolicy(
            enabled=self.enabled, default=self.default,
            agent=dict(self.agents).get(agent, Requirement.NONE),
            tool=dict(self.tools).get(name, Requirement.NONE),
        )

    def restrict(self, agent: str, name: str, trusted: VerificationPolicy) -> VerificationPolicy:
        """An integration can impose additional restrictions but cannot weaken an operator rule."""
        configured = self.policy(agent, name)
        minimum = configured.accepted_methods()
        if minimum is None:
            # Turning off verification must also deny a protected integration.
            if not self.enabled and trusted.accepted_methods() is not None:
                return VerificationPolicy(False, tool=Requirement.EITHER)
            return trusted
        allowed = trusted.accepted_methods()
        if allowed is None:
            return configured
        common = allowed & minimum
        if not common:
            return VerificationPolicy(False, tool=Requirement.EITHER)
        return VerificationPolicy(True, tool=Requirement(common))
