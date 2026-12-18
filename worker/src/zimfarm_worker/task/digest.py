import hashlib
import pathlib

DIGEST_ALGORITHMS = ("md5", "sha1", "sha256")


def get_file_digests(fpath: pathlib.Path) -> dict[str, str]:
    """Return lowercase hex digests of a file for the supported algorithms."""
    hashers = {
        algorithm: hashlib.new(algorithm, usedforsecurity=False)
        for algorithm in DIGEST_ALGORITHMS
    }
    with fpath.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            for hasher in hashers.values():
                hasher.update(chunk)
    return {algorithm: hasher.hexdigest() for algorithm, hasher in hashers.items()}
