# AVA agent read catalog

The AVA agent reads AVA through two tools: `discover` lists the reviewed read
resources, and `ava_read` reads one of them. Each resource is a typed adapter in
`admin_ui/backend/catalog/adapters/<topic>.py`, listed in
`admin_ui/backend/catalog/manifest.yaml` and indexed in the generated
`admin_ui/backend/catalog/catalog.json`.

An adapter calls the same service functions as its Admin route, with the
principal that was resolved for this request. It never runs FastAPI
dependencies, a test client or loopback HTTP, and it never acts as an
administrator for someone else.

The agent lane consuming these Core resources is in `ava_bot/harness/`, packaged
with chat channels in the optional AVA Bot service. Its Elastic License 2.0 does
not change the MIT licence of these Core catalog adapters.

## Add a resource

1. Choose a read route whose policy is `cap(calls.read)`, `cap(calls.content)`,
   `cap(config.read)` or `authenticated`. ADMIN-only routes (the default when a
   route declares no policy) and session-approval routes cannot be resources.
2. In the topic module, define a Pydantic params model (based on `Params`, which
   forbids unknown fields) and a result model.
3. Write the adapter with `@adapter(policy=..., audiences=..., params=...,
   result=..., fields=...)`. Copy any extra guard the route applies, for example
   a human-session check, and raise `catalog.Refused` when it fails.
4. Give every path a class in `fields`. Paths use `a.b` for keys, `a[]` for list
   items and `a{}` for map values. Also classify every path of the route's
   response model, including fields the adapter does not emit.
5. Add the manifest entry. Its `policy` and `audiences` must match the adapter.
6. Run `python scripts/generate_catalog.py` with the Admin backend Python
   environment and commit the updated `catalog.json`.
7. Add the resource to the fixture reads in
   `admin_ui/backend/tests/agent_catalog/test_agent_catalog_leaks.py` if it needs
   parameters.

Audiences are `direct`, `call_content`, `counts` and `phone`. Declare `counts`
only for aggregates that name no agent, caller or provider. No resource
declares `phone`.

## The four privacy classes

| Class | Meaning |
| --- | --- |
| `business` | Operational data, such as states, counts, routing labels and timestamps. It is returned after the shared redaction. |
| `caller_pii` | Caller numbers, names, contact details and free text that can quote them. It is returned after the shared redaction. Without `calls.content`, numbers are masked. With `calls.content`, the read reports `taint_added` to Core. |
| `secret` | Credentials, prompts and other private operator text. The value is replaced with `[REDACTED]`. |
| `drop` | The field is removed. Use this for fields the agent does not need. |

`ava_read` removes any path that has no class.

## Why generation fails

`scripts/generate_catalog.py` imports the Admin app offline to read its OpenAPI
schema. It refuses to write `catalog.json` when:

- a manifest route does not exist;
- an adapter policy is weaker than the route's effective policy, or the route
  is ADMIN-only or needs session approval;
- a path in the adapter result or the route response has no class (the error
  names the path), or a class names a path that neither schema has;
- the shared secret classifier (`assistant/redaction.py`) treats a key on a
  path as private, but the path is not `secret` or `drop`;
- the shared caller-identity rules treat a path as a phone number or a person,
  but the path is not `caller_pii`, `secret` or `drop`.

The secret check uses the shared redaction rules, which also hide a value when
any key on its path looks private. For example, they hide a key named `notes`
or `key`, so give an emitted field a different name.

`python scripts/generate_catalog.py --check` validates without writing. The
Admin backend tests run it in a clean interpreter, so CI fails when
`catalog.json` is stale. The catalog version is a SHA-256 hash of the
manifest, the adapter sources and the classified route schemas. At runtime, `ava_read` refuses to serve when
`catalog.json` does not match the manifest and adapters.
