# Synthetic Frogman catalog fixtures

Protocol provenance: official Frogman release v2.9.2, peeled source commit
[`c0360c7727229fc8fa9399fca8ebf9abec09e850`](https://github.com/mwtcmi/frogman/tree/c0360c7727229fc8fa9399fca8ebf9abec09e850).
The primary contract is the [integration guide at that commit](https://github.com/mwtcmi/frogman/blob/c0360c7727229fc8fa9399fca8ebf9abec09e850/INTEGRATION.md);
all file references below are to that same pinned source. No real module is contacted.

- `INTEGRATION.md`: fixed GET catalog path and `X-Frogman-Token` header.
- `Frogman.class.php`, `handleCatalog()`: top-level status/module/version/tool_count/tools;
  installed version from `FreePBX::Modules()->getInfo('frogman')`.
- `Frogman.class.php`, `getToolList()`: name, description, legacy permission only.
- [`module.xml`](https://github.com/mwtcmi/frogman/blob/c0360c7727229fc8fa9399fca8ebf9abec09e850/module.xml): declared version 2.9.2 and AGPLv3 licence.
- `Tools/AbstractTool.php`: permissionLevel and requiredPermission are distinct.

The tests invent tool descriptions, tokens, origin, account identities, counts
and data. Tool names shown in the public guide/source identify schema examples;
their fixture permission values are not an authorization manifest. A synthetic
changing tool with null legacy permission deliberately proves that discovery
cannot infer read safety. No caller/member/config object content is copied.
No upstream implementation is vendored.

MockTransport reproduces the actual HTTP envelope and raw streaming behavior.
Canary catalog descriptions and links must cause no extra request or tool call.
These tests establish neither an installed FreePBX runtime nor its TLS setup,
complete catalog/tool compatibility, token provisioning or behavior on an installed PBX.

The passive-tool fixtures cover the seven permitted requests, strict result shapes, per-group authorization, session revocation and extension-directory coverage. All returned rows and credentials are invented.

Private-CA tests use invented certificates and TLS peers. They check connection-scoped trust, normal hostname verification and certificate failures without disabling TLS. Read-level ring-group requests display current members and manual FreePBX instructions; no membership dry run or write request is tested or offered.
