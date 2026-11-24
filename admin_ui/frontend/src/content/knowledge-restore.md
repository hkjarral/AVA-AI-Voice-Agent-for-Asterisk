# Restore knowledge from a configuration backup

Configuration import preserves the installed knowledge vault. To use notes from a backup, a host administrator extracts its `knowledge/` folder separately. The Knowledge page then shows the number of notes in the replacement folder and asks an administrator to adopt it.

Run the commands below from the directory containing the default Linux Docker Compose installation. Its shared data directory is `./data`. Use a configuration backup from your installation and schedule a pause in Admin editing. Keep the ZIP and the previous vault private.

## Extract and review

Set the backup path in the first line. These commands create a new private directory on the same filesystem. They extract only the folder order and supported Markdown members. Existing files in the installation are untouched.

```sh
BACKUP=/absolute/path/to/config-backup.zip
base=./data/knowledge
stage=$(mktemp -d "$base/.restore-XXXXXXXX")
python3 - "$BACKUP" "$stage" <<'PY'
import json, os, pathlib, stat, sys, zipfile
os.umask(0o027)

out = pathlib.Path(sys.argv[2])
def valid(name):
    return (bool(name.strip()) and len(name) <= 80 and not name.startswith(".")
            and all(c.isalpha() or c.isdecimal() or c in " -_." for c in name))

with zipfile.ZipFile(sys.argv[1]) as archive:
    members = [m for m in archive.infolist() if m.filename.startswith("knowledge/")]
    seen, size, notes = set(), 0, 0
    for m in members:
        parts = m.filename.split("/")
        if m.filename in seen or stat.S_ISLNK(m.external_attr >> 16):
            raise SystemExit("Duplicate or linked knowledge member")
        seen.add(m.filename)
        if m.filename != "knowledge/folders.json":
            if (len(parts) not in (3, 4) or parts[:2] != ["knowledge", "vault"]
                    or not all(valid(n) for n in parts[2:])
                    or not parts[-1].endswith(".md") or not parts[-1][:-3].strip()):
                raise SystemExit("Unexpected knowledge member")
            notes += 1
        size += m.file_size
        if m.file_size > 512*1024 or notes > 5000 or size > 64*1024*1024:
            raise SystemExit("Knowledge snapshot exceeds its supported size")
    if "knowledge/folders.json" not in seen:
        raise SystemExit("This ZIP has no complete knowledge snapshot")
    order = json.loads(archive.read("knowledge/folders.json"))
    if not isinstance(order, list) or not all(isinstance(n, str) and valid(n) for n in order) or len(set(order)) != len(order):
        raise SystemExit("Invalid folder order")
    (out / "knowledge/vault").mkdir(parents=True, mode=0o750)
    for folder in order:
        if folder != "General":
            (out / "knowledge/vault" / folder).mkdir(mode=0o750)
    for m in members:
        data = archive.read(m)
        data.decode("utf-8")
        target = out / m.filename
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as file:
            file.write(data)
print(f"Extracted {notes} notes and {size} uncompressed bytes for review.")
PY
```

Continue only after successful extraction and review. The prior notes, pending uploads, version history and original documents are separate from these extracted files.

## Switch and confirm

In the same shell, verify that the Admin service is named `admin_ui` in this installation. The commands below preserve the existing vault and folder-order file inside the private recovery directory before installing the reviewed files. Run them as an operator with permission to preserve the current Linux ownership and restart Admin.

```sh
(
    set -e
    test -d "$base/vault"
    test ! -L "$base/vault"
    test -d "$stage/knowledge/vault"
    test -f "$stage/knowledge/folders.json"
    mkdir -m 700 "$stage/previous"
    chown -R --reference="$base/vault" "$stage/knowledge"
    docker compose stop admin_ui
    mv -T "$base/vault" "$stage/previous/vault"
    if test -e "$base/folders.json"; then
        mv -T "$base/folders.json" "$stage/previous/folders.json"
    fi
    mv -T "$stage/knowledge/vault" "$base/vault"
    mv -T "$stage/knowledge/folders.json" "$base/folders.json"
    docker compose start admin_ui
)
```

If a move fails, leave Admin stopped and inspect the recovery directory before proceeding. The previous vault is under `$stage/previous/vault`. Keep that directory until recovery is confirmed.

Sign in to Admin as an administrator and open **Knowledge**. Verify the displayed note count, choose **Use this folder as the knowledge vault**, and confirm. Change History records the approval before the search index is rebuilt. Test a question to verify the restored sources and their order.
