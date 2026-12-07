"""Explicit principal for isolated legacy route tests which exercise administrator behavior."""
from services.accounts import ROLE_CAPABILITIES
from services.principal import Principal, get_principal

ADMIN = Principal("user", "fixture-admin", "fixture-admin", ROLE_CAPABILITIES["admin"], True)


def authorize_admin(app):
    app.dependency_overrides[get_principal] = lambda: ADMIN
