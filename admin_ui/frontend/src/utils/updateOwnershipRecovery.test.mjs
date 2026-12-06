// @vitest-environment node
import { spawnSync } from 'node:child_process';
import { readFileSync, mkdtempSync, mkdirSync, writeFileSync, linkSync, symlinkSync, rmSync, realpathSync } from 'node:fs';
import {tmpdir, userInfo} from 'node:os';
import {join} from 'node:path';
import { describe, expect, it } from 'vitest';
import {
    isolatedIndexRepairTemplate,
    ownershipRefusal,
    ownershipRecoveryStage,
    ownershipRecoveryTemplate,
} from './updateOwnershipRecovery';

describe('exact ownership diagnostics', () => {
    it.each(['Git metadata', 'updater state'])('recognizes only the %s guard line', kind => {
        const line = `ERR: checkout owner UID 1000 differs from ${kind} owner UID 0 at /synthetic/install/.git/index; use host CLI recovery`;
        expect(ownershipRefusal(line)).toBe(true);
        expect(ownershipRefusal(`other output\n${line}\ntrailer`)).toBe(true);
        expect(ownershipRefusal(`prefix ${line}`)).toBe(false);
        expect(ownershipRefusal(line + ' extra')).toBe(false);
        expect(ownershipRefusal(line.replace(kind, 'tracked path'))).toBe(false);
    });

    it.each(['ERR: unrelated failure', 'Git metadata owner differs', '', null])(
        'does not reclassify an ordinary failure',
        value => {
            expect(ownershipRefusal(value)).toBe(false);
        }
    );
});

describe('release-stage recovery commands', () => {
    it('keeps both copyable guide commands identical to the guarded templates', () => {
        const guide = readFileSync(
            new URL('../../../../docs/UPGRADE_7_7_6.md', import.meta.url),
            'utf8'
        );
        expect(guide).toContain('## Update file ownership');
        expect(guide).toContain(isolatedIndexRepairTemplate);
        expect(guide).toContain(ownershipRecoveryTemplate('7.7.6'));
        expect(guide).toContain(ownershipRecoveryTemplate('8'));
    });
    it.each([
        ['v7.7.6', '7.7.6'],
        ['v7.7.6-rc.1', '7.7.6'],
        ['v7.7.7', '7.7.6'],
        ['v7.7.10-rc.1', '7.7.6'],
        ['v8.0.0', '8'],
        ['v8.1.0-rc.2', '8'],
        ['main', null],
        ['release/7.7', '7.7.6'],
        ['v7.7.5', null],
        ['v8.0.0.$(command)', null],
    ])('classifies %s without shell interpolation', (ref, stage) => {
        expect(ownershipRecoveryStage(ref)).toBe(stage);
    });

    it.each(['7.7.6', '8'])(
        'refuses unresolved or wrong-stage values before commands for %s',
        stage => {
            const template = ownershipRecoveryTemplate(stage);
            const placeholder =
                stage === '8'
                    ? 'REPLACE_WITH_VERIFIED_8_X_RELEASE_OR_RC_TAG'
                    : 'release/7.7';
            const wrong = stage === '8' ? 'v7.7.6' : 'v8.0.0';
            for (const ref of [...(stage === '8' ? [placeholder] : []), 'v7.7.5', 'main', wrong]) {
                const script = template
                    .replace(placeholder, ref)
                    .replace('/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH', '/synthetic/install');
                const result = spawnSync(
                    '/bin/bash',
                    [
                        '-c',
                        [
                            'curl() { echo UNSAFE >&2; return 99; }',
                            'sudo() { echo UNSAFE >&2; return 99; }',
                            'mktemp() { echo UNSAFE >&2; return 99; }',
                            script,
                        ].join('\n'),
                    ],
                    { encoding: 'utf8', timeout: 2000 }
                );
                expect(result.status).toBe(2);
                expect(result.stderr).not.toContain('UNSAFE');
            }
        }
    );

    it.each([
        ['7.7.6', 'v7.7.6-rc.1'],
        ['8', 'v8.0.0-rc.1'],
    ])('pins both download and invocation for %s', (stage, ref) => {
        const placeholder =
            stage === '8'
                ? 'REPLACE_WITH_VERIFIED_8_X_RELEASE_OR_RC_TAG'
                : 'release/7.7';
        const script = ownershipRecoveryTemplate(stage)
            .replace(placeholder, ref)
            .replace('/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH', '/synthetic/install');
        const result = spawnSync(
            '/bin/bash',
            [
                '-c',
                [
                    'mktemp() { printf synthetic-script; }',
                    'curl() { printf "curl %s\\n" "$*"; }',
                    'sudo() { printf "sudo %s\\n" "$*"; }',
                    'rm() { :; }',
                    script,
                ].join('\n'),
            ],
            { encoding: 'utf8', timeout: 2000 }
        );
        expect(result.status).toBe(0);
        expect(result.stdout).toContain(`/${ref}/scripts/update-recover.sh`);
        expect(result.stdout).toContain(`--repo /synthetic/install --ref ${ref} --include-ui`);
    });

    it.each([
        ['7.7.6', 'v7.7.6'],
        ['8', 'v8.0.0'],
    ])('rejects an unresolved installation for %s before commands', (stage, ref) => {
        const placeholder =
            stage === '8'
                ? 'REPLACE_WITH_VERIFIED_8_X_RELEASE_OR_RC_TAG'
                : 'release/7.7';
        const result = spawnSync(
            '/bin/bash',
            [
                '-c',
                [
                    'curl() { echo UNSAFE >&2; return 99; }',
                    'sudo() { echo UNSAFE >&2; return 99; }',
                    'mktemp() { echo UNSAFE >&2; return 99; }',
                    ownershipRecoveryTemplate(stage).replace(placeholder, ref),
                ].join('\n'),
            ],
            { encoding: 'utf8', timeout: 2000 }
        );
        expect(result.status).toBe(2);
        expect(result.stderr).toContain('confirmed absolute installation path');
        expect(result.stderr).not.toContain('UNSAFE');
    });
});

describe('isolated index repair guard', () => {
    it('pins the only privileged mutation to an fd after the full inventory', () => {
        expect(isolatedIndexRepairTemplate).toContain("os.fchown(index, owner.pw_uid, owner.pw_gid)");
        expect(isolatedIndexRepairTemplate).toContain("os.O_NOFOLLOW");
        expect(isolatedIndexRepairTemplate).toContain("original.st_nlink != 1");
        expect(isolatedIndexRepairTemplate).toContain("paths = {'.git', '.agent'}");
        expect(isolatedIndexRepairTemplate).toContain("['git', '--git-dir=.git', '--work-tree=.', 'ls-files', '-z']");
        expect(isolatedIndexRepairTemplate).toContain('preexec_fn=as_owner');
        expect(isolatedIndexRepairTemplate).not.toContain('chown -R');
    });
    it('refuses unchanged placeholders before any filesystem mutation', () => {
        const python = isolatedIndexRepairTemplate.split("<<'PY'\n")[1].slice(0, -3);
        const result = spawnSync('python3', ['-','/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH','REPLACE_WITH_CONFIRMED_INSTALLATION_ACCOUNT'], {input:python, encoding:'utf8'});
        expect(result.status).not.toBe(0);
        expect(result.stderr).toContain('replace the installation path and account placeholders');
    });
});

describe('real filesystem minimal-repair refusals', () => {
    it.each(['single-owner', 'hard-link', 'symlink'])('leaves %s index unchanged', kind => {
        const repo = realpathSync(mkdtempSync(join(tmpdir(), 'ava-index-guard-')));
        try {
            mkdirSync(join(repo, '.git'));
            const index = join(repo, '.git/index');
            const other = join(repo, 'other');
            writeFileSync(other, 'preserve');
            if (kind === 'hard-link') linkSync(other,index);
            else if (kind === 'symlink') symlinkSync(other,index);
            else writeFileSync(index,'preserve');
            const python = isolatedIndexRepairTemplate.split("<<'PY'\n")[1].slice(0, -3);
            const result = spawnSync('python3', ['-',repo,userInfo().username], {input:python, encoding:'utf8'});
            expect(result.status).not.toBe(0);
            expect(readFileSync(other,'utf8')).toBe('preserve');
            expect(readFileSync(index,'utf8')).toBe('preserve');
        } finally {rmSync(repo,{recursive:true,force:true});}
    });
});

it('pins the actual selected maintenance branch or published tag without accepting arbitrary shell text', () => {
    for (const ref of ['release/7.7','v7.7.6','v7.7.6-rc.1','v7.7.7']) {
        expect(ownershipRecoveryTemplate('7.7.6',ref)).toContain(`AAVA_RECOVERY_REF='${ref}'`);
    }
    expect(ownershipRecoveryTemplate('7.7.6',"v7.7.6'; touch /tmp/unsafe")).toContain("AAVA_RECOVERY_REF='release/7.7'");
    expect(ownershipRecoveryTemplate('8','v7.7.6')).toContain('REPLACE_WITH_VERIFIED_8_X_RELEASE_OR_RC_TAG');
});
