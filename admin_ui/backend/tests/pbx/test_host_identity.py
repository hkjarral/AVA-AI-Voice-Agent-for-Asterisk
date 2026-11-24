from types import SimpleNamespace
from services.pbx_host_identity import HOST_CLI


def test_local_host_identity_cannot_be_reconstructed_by_an_http_principal():
    assert (HOST_CLI.kind, HOST_CLI.id) == ("host", "host:local-console")
    assert SimpleNamespace(kind=HOST_CLI.kind, id=HOST_CLI.id) != HOST_CLI
