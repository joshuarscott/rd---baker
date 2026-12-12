"""Private runtime storage and a cross-process writer lock."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path

RUNTIME_FOLDER = Path(__file__).resolve().parents[1] / "data"


def read_posts(data_dir):
    path = Path(data_dir) / "posts.json"
    posts = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else []
    if (not isinstance(posts, list) or any(
            not isinstance(post, dict) or type(post.get("id")) is not int or post["id"] < 1
            for post in posts) or len({post["id"] for post in posts}) != len(posts)):
        raise ValueError("Invalid posts.json: expected records with unique positive integer IDs. Restore a private backup before retrying.")
    for post in posts:
        if (not isinstance(post.get('text'), str) or
                any(key in post and not isinstance(post[key], str)
                    for key in ('area', 'kind', 'route', 'need_type')) or
                any(key in post and (not isinstance(post[key], list) or
                    not all(isinstance(value, str) for value in post[key]))
                    for key in ('places', 'needs', 'need_types', 'processing_warnings')) or
                ('duplicate_of' in post and post['duplicate_of'] is not None and type(post['duplicate_of']) is not int)):
            raise ValueError("Invalid posts.json record fields. Restore a private backup before retrying.")
    return posts


@contextmanager
def writer_lock(data_dir):
    path = Path(data_dir)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path / ".writer.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BlockingIOError("ReliefDesk data directory is busy. No new message was acknowledged; retry when the writer finishes.") from None
        yield
    finally:
        os.close(descriptor)
