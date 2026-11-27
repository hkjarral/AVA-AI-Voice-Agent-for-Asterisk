// @vitest-environment node
import { spawnSync } from 'node:child_process';
import { describe, expect, it } from 'vitest';
import { OWNERSHIP_RECOVERY_TEMPLATE } from './updateOwnershipRecovery';

describe('ownership recovery command template guards', () => {
  it.each([
    ['unresolved placeholders', OWNERSHIP_RECOVERY_TEMPLATE, 'verified corrected 8.x'],
    ['unresolved installation', OWNERSHIP_RECOVERY_TEMPLATE.replace('REPLACE_WITH_VERIFIED_8_X_RELEASE_OR_RC_TAG', 'v8.0.0-rc.1'), 'confirmed absolute installation path'],
    ['old release', OWNERSHIP_RECOVERY_TEMPLATE.replace('REPLACE_WITH_VERIFIED_8_X_RELEASE_OR_RC_TAG', 'v7.7.5'), 'verified corrected 8.x'],
    ['branch', OWNERSHIP_RECOVERY_TEMPLATE.replace('REPLACE_WITH_VERIFIED_8_X_RELEASE_OR_RC_TAG', 'main'), 'verified corrected 8.x'],
  ])('refuses %s before any network or privileged command', (_name, template, message) => {
    const result = spawnSync('/bin/bash', ['-c', [
      'curl() { printf "UNSAFE CURL\\n" >&2; return 99; }',
      'sudo() { printf "UNSAFE SUDO\\n" >&2; return 99; }',
      'mktemp() { printf "UNSAFE MKTEMP\\n" >&2; return 99; }',
      template,
    ].join('\n')], { encoding:'utf8', timeout:2000 });
    expect(result.error).toBeUndefined();
    expect(result.status).toBe(2);
    expect(result.stderr).toContain(message);
    expect(result.stderr).not.toContain('UNSAFE');
    expect(result.stdout).toBe('');
  });
});
