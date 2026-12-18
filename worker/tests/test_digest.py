import hashlib

from zimfarm_worker.task.digest import get_file_digests


def test_get_file_digests(tmp_path):
    fpath = tmp_path / "test.zim"
    content = b"a test zim"
    fpath.write_bytes(content)

    expected = {
        algorithm: hashlib.new(
            algorithm, usedforsecurity=False, data=content
        ).hexdigest()
        for algorithm in ("md5", "sha1", "sha256")
    }
    assert get_file_digests(fpath) == expected
