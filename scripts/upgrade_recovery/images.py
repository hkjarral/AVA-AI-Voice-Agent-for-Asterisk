"""Read-only, content-only Docker/OCI archive admission. Never extracts or loads."""

import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import tarfile


class ImageArchiveError(ValueError):
    pass


_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_MANIFEST = {
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
}
_INDEX = {
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
}


def _bad():
    raise ImageArchiveError(
        "Saved image archive is not an exact, self-contained, untagged image set."
    )


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            _bad()
        value[key] = item
    return value


def validate_image_archive(path, expected_ids):
    """Bind classic config IDs or native OCI descriptor IDs to all blob bytes.

    OCI image IDs can be manifest/index digests, not Docker config digests.
    Layer payload is streamed for hashing, never held in memory or extracted.
    """
    expected = set(expected_ids)
    if (
        not expected
        or len(expected) > 64
        or any(not isinstance(x, str) or not _DIGEST.fullmatch(x) for x in expected)
    ):
        _bad()
    try:
        with tarfile.open(str(Path(path)), "r:") as archive:
            members = {}
            proofs = {}
            for member in archive:
                name = PurePosixPath(member.name)
                if (
                    name.is_absolute()
                    or ".." in name.parts
                    or member.issym()
                    or member.islnk()
                    or not (member.isfile() or member.isdir())
                ):
                    _bad()
                key = name.as_posix()
                if key in members or len(members) >= 100000:
                    _bad()
                members[key] = member
                if member.isfile():
                    if member.size > 128 * 1024**3:
                        _bad()
                    digest = hashlib.sha256()
                    stream = archive.extractfile(member)
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                    proofs[key] = {
                        "digest": "sha256:" + digest.hexdigest(),
                        "size": member.size,
                    }
                    if key.startswith("blobs/sha256/") and (
                        len(key) != len("blobs/sha256/") + 64
                        or proofs[key]["digest"] != "sha256:" + key.rsplit("/", 1)[1]
                    ):
                        _bad()

            def read_json(name):
                member = members.get(name)
                if (
                    member is None
                    or not member.isfile()
                    or member.size > 4 * 1024 * 1024
                ):
                    _bad()
                try:
                    return json.loads(
                        archive.extractfile(member).read().decode("utf-8"),
                        object_pairs_hook=_object,
                        parse_constant=lambda _: _bad(),
                    )
                except (ValueError, UnicodeError, RecursionError):
                    _bad()

            compatibility = read_json("manifest.json")
            if (
                not isinstance(compatibility, list)
                or not 1 <= len(compatibility) <= 128
            ):
                _bad()
            config_ids = set()
            compatibility_configs = set()
            for row in compatibility:
                if not isinstance(row, dict) or row.get("RepoTags") not in (None, []):
                    _bad()
                config = row.get("Config")
                layers = row.get("Layers")
                if (
                    not isinstance(config, str)
                    or config not in proofs
                    or not isinstance(layers, list)
                    or len(layers) > 1024
                ):
                    _bad()
                if any(
                    not isinstance(layer, str) or layer not in proofs
                    for layer in layers
                ):
                    _bad()
                body = read_json(config)
                if not isinstance(body, dict):
                    _bad()
                if config in compatibility_configs:
                    _bad()
                config_ids.add(proofs[config]["digest"])
                compatibility_configs.add(config)
            if "repositories" in members and read_json("repositories") != {}:
                _bad()

            if "index.json" not in members:
                # Classic Docker IDs are exactly the complete config JSON bytes.
                if config_ids != expected:
                    _bad()
                for row in compatibility:
                    config = read_json(row["Config"])
                    diffs = (config.get("rootfs") or {}).get("diff_ids")
                    if not isinstance(diffs, list) or len(diffs) != len(row["Layers"]):
                        _bad()
                    if any(
                        proofs[layer]["digest"] != digest
                        for layer, digest in zip(row["Layers"], diffs)
                    ):
                        _bad()
                return {
                    "format": "docker",
                    "image_ids": sorted(expected),
                    "config_ids": sorted(config_ids),
                    "untagged": True,
                    "archive_entries": len(members),
                }

            layout = read_json("oci-layout")
            if (
                not isinstance(layout, dict)
                or layout.get("imageLayoutVersion") != "1.0.0"
            ):
                _bad()
            index = read_json("index.json")
            if not isinstance(index, dict) or index.get("schemaVersion") != 2:
                _bad()
            if index.get("annotations"):
                _bad()
            roots = index.get("manifests")
            if not isinstance(roots, list) or not roots or len(roots) > 64:
                _bad()
            if len(
                {item.get("digest") for item in roots if isinstance(item, dict)}
            ) != len(roots):
                _bad()
            if {
                item.get("digest") for item in roots if isinstance(item, dict)
            } != expected:
                _bad()
            seen = set()
            oci_configs = set()
            layer_digests = set()
            sequences = {}

            def descriptor(value, depth=0):
                if not isinstance(value, dict) or depth > 8 or len(seen) > 10000:
                    _bad()
                digest = value.get("digest")
                size = value.get("size")
                if (
                    not isinstance(digest, str)
                    or not _DIGEST.fullmatch(digest)
                    or type(size) is not int
                    or size < 0
                    or value.get("urls")
                ):
                    _bad()
                annotations = value.get("annotations") or {}
                if not isinstance(annotations, dict):
                    _bad()
                for key in (
                    "org.opencontainers.image.ref.name",
                    "io.containerd.image.name",
                ):
                    if annotations.get(key) not in (None, "", digest):
                        _bad()
                name = "blobs/sha256/" + digest[7:]
                if name not in proofs or proofs[name] != {
                    "digest": digest,
                    "size": size,
                }:
                    _bad()
                kind = value.get("mediaType")
                if digest in seen:
                    return
                seen.add(digest)
                if kind in _INDEX:
                    document = read_json(name)
                    if (
                        not isinstance(document, dict)
                        or document.get("schemaVersion") != 2
                        or not isinstance(document.get("manifests"), list)
                    ):
                        _bad()
                    for child in document["manifests"]:
                        descriptor(child, depth + 1)
                elif kind in _MANIFEST:
                    document = read_json(name)
                    if (
                        not isinstance(document, dict)
                        or document.get("schemaVersion") != 2
                    ):
                        _bad()
                    config = document.get("config")
                    layers = document.get("layers")
                    if (
                        not isinstance(config, dict)
                        or not isinstance(layers, list)
                        or len(layers) > 1024
                    ):
                        _bad()
                    descriptor(config, depth + 1)
                    oci_configs.add(config["digest"])
                    sequences.setdefault(config["digest"], set()).add(
                        tuple(
                            layer.get("digest")
                            for layer in layers
                            if isinstance(layer, dict)
                        )
                    )
                    for layer in layers:
                        descriptor(layer, depth + 1)
                        layer_digests.add(layer["digest"])
                elif kind in (
                    "application/vnd.oci.image.config.v1+json",
                    "application/vnd.docker.container.image.v1+json",
                ):
                    if not isinstance(read_json(name), dict):
                        _bad()
                elif kind not in (
                    "application/vnd.oci.image.layer.v1.tar",
                    "application/vnd.oci.image.layer.v1.tar+gzip",
                    "application/vnd.oci.image.layer.v1.tar+zstd",
                    "application/vnd.docker.image.rootfs.diff.tar.gzip",
                ):
                    _bad()

            for item in roots:
                descriptor(item)
            if not config_ids <= oci_configs:
                _bad()
            for row in compatibility:
                sequence = tuple(proofs[name]["digest"] for name in row["Layers"])
                if sequence not in sequences.get(
                    proofs[row["Config"]]["digest"], set()
                ):
                    _bad()
            return {
                "format": "oci",
                "image_ids": sorted(expected),
                "config_ids": sorted(config_ids),
                "untagged": True,
                "archive_entries": len(members),
                "verified_descriptors": len(seen),
            }
    except ImageArchiveError:
        raise
    except (
        OSError,
        tarfile.TarError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
    ):
        _bad()
