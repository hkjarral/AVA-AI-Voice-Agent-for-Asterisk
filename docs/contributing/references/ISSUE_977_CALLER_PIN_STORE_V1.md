# Caller PIN store

[Agreed on #977](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/977) · [Store](../../../admin_ui/backend/services/caller_pins.py) · [Synthetic tests](../../../admin_ui/backend/tests/test_caller_pins.py) · [Core contract](ISSUE_977_CALLER_VERIFICATION_V1.md)

**Store and tests only.** Nothing creates a store yet. This adds no Admin route,
screen, setting, signed request, enrollment or enforcement. Live calls are unchanged.

## Two files

| File | Holds | Where |
| --- | --- | --- |
| `caller-pins.db` | Profiles, salted scrypt hashes and attempts | The private Admin state volume |
| `caller-pins-vault.db` | The hashing key, limits, each live subject and the erasure queue | Outside that volume |

Both files are private to the Admin user (0600). Every open enforces this before reading, so a file
copied back with wider permissions is tightened, or refused if that fails. The store refuses other
file names and a vault anywhere inside the Admin state directory. A copy of the Admin volume alone
therefore can't be used to guess PINs offline.
The vault lists caller numbers for live profiles, so protect it as personal data. A caller's
number leaves the queue once their old scope is blocked. Configuration downloads refuse both
files, including links to them.

Every write changes both files in one SQLite transaction. Keep them on local disks with the
default rollback journal, because SQLite can't commit two files atomically in WAL mode.

## Checking a PIN

- `find` names a candidate for a tenant and number. It proves nothing. Core supplies the number
  in one canonical form.
- `verify` returns the tenant, subject, call and attempt it was given with one outcome: verified,
  wrong, locked or unavailable. The receiver must match all four. Use a fresh attempt ID for each
  check. Never resend a check whose reply was lost.
- An attempt is counted as wrong before the PIN is compared. A crash or a parallel call never
  gives a free guess. A check refused as busy is not counted.
- `is_current` answers whether a subject is still live. Ask before each protected action, before
  releasing a private result and before a write. An exception means deny.
- Speak the same sentence for wrong and locked.

By default, 5 wrong PINs in 15 minutes lock the profile for 15 minutes, and 10 in a row lock it
until an administrator clears it. A correct PIN ends the second count but not the first. The
limits are stored and can be changed. The newest wrong attempts are kept until a reset. Times
use the system clock: setting it back normally keeps a lock and can bring back an expired one.
Setting it forward can end a timed lock early but never the 10-in-a-row lock.

## Reset and enrollment

`reset` removes the PIN, retires the subject and queues its erasure in one transaction. A check
still running looks again before it answers, so it can't verify a retired subject. An action
already sent can't be recalled.

| Queue state | Meaning | Next step |
| --- | --- | --- |
| queued | The memory owner may still accept this subject | `scope_blocked` once it refuses every read and write |
| blocked | The caller may enroll again under a new random subject | `erased` once the provider confirms deletion |

A failed deletion stays in the queue with a count and a fixed error code. Without a memory
provider, the enrollment owner can report the scope blocked and erased straight away.

`create` stores the caller's own PIN and refuses easy ones. It does not prove that the caller
owns the number.

## After a restore

Each write advances a revision in both files. Restoring or losing one file leaves them different,
and every check, lookup and enrollment is refused. A PIN check also needs the vault to list the
subject as live.

1. Stop Admin before you copy a file back. Remove only that file's leftover `-journal`, which SQLite
   could otherwise replay into the older copy. Leave any `-mj` file: the other file may need it.
2. Before calls start, run `recover`. Pass `vault_restored=True` if the vault was restored, lost or
   newly created. The files can't show that. `recover` removes all PINs, replaces the key, queues
   every known subject for erasure and keeps the vault's limits.
3. Follow its answer:
   - **True:** the vault was never replaced, so it also lists subjects created after the backup.
     Callers can enroll once their old scope is blocked.
   - **False:** the vault was replaced or is behind the store, so some subjects may be in neither
     file. Access stays blocked until an administrator confirms with `confirm_unlisted_erased` that
     no other PIN data remains in memory.

Always run it, even if nothing looks wrong. The store can't detect both files restored from the same
moment, and losing both files starts a new, empty store. An unreadable file must be removed first,
which counts as losing it.

## Still to do

The vault gets its own private volume, mounted only in Admin and separate from `admin_state`. That
mount comes with the Admin integration. Version 1 relies on an administrator confirming each
recovery, audited without caller or PIN data.

The Admin API and screen, the vault mount, the signed and confidential engine channel,
audit entries, alerts for many failures, enrollment and the memory owner's side of the erasure are
separate pieces.
