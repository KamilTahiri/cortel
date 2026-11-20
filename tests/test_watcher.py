import shutil
from pathlib import Path

from conftest import wait_for
from second_brain.models import Memory
from second_brain.parser import write_file
from second_brain.watcher import VaultWatcher


class CountingEmbedder:
    def __init__(self, inner):
        self.inner = inner
        self.name = inner.name
        self.dim = inner.dim
        self.documents = 0

    def embed_documents(self, texts):
        self.documents += len(texts)
        return self.inner.embed_documents(texts)

    def embed_query(self, text):
        return self.inner.embed_query(text)


def _setup(brain):
    target = brain.write_memory("Retry policy for uploads", "workflow", "polyforge",
                                "Exponential backoff on S3 uploads.", "Retry 5 times.")
    source = brain.write_memory("Upload pipeline", "architecture", "polyforge",
                                "Assets go to S3 via a queue.", "Details.", relates_to=[target["id"]])
    return target, source


def test_move_preserves_links_via_watcher(brain):
    target, source = _setup(brain)
    old_path = Path(target["filepath"])
    new_path = brain.vault_dir / "archive" / "renamed" / "whatever-name.md"
    with VaultWatcher(brain.db, debounce=0.1, delete_grace=0.3):
        new_path.parent.mkdir(parents=True)
        shutil.move(old_path, new_path)
        wait_for(lambda: brain.db.get_node(target["id"])["filepath"] == "archive/renamed/whatever-name.md")

    [read] = brain.read_memory([target["id"]])
    assert read["filepath"] == str(new_path)
    assert read["body"] == "Retry 5 times."
    linked = brain.traverse_graph(source["id"])
    assert [(n["id"], n["relation_type"], n["direction"]) for n in linked] == [
        (target["id"], "relates_to", "out")
    ]
    back = brain.traverse_graph(target["id"])
    assert [(n["id"], n["direction"]) for n in back] == [(source["id"], "in")]


def test_move_does_not_reembed(brain):
    target, _ = _setup(brain)
    counter = CountingEmbedder(brain.embedder)
    brain.db.embedder = counter
    new_path = brain.vault_dir / "moved.md"
    shutil.move(target["filepath"], new_path)
    counts = brain.db.index_file(new_path)
    assert counts["moved"] == 1
    assert counter.documents == 0
    assert brain.db.remove_path(Path(target["filepath"])) is None  # stale path: nothing removed
    assert brain.db.get_node(target["id"])["filepath"] == "moved.md"


def test_edit_and_delete_via_watcher(brain):
    target, source = _setup(brain)
    path = Path(target["filepath"])
    with VaultWatcher(brain.db, debounce=0.1, delete_grace=0.3):
        mem = Memory(id=target["id"], title="Retry policy for uploads", type="workflow",
                     project="polyforge", summary="Linear backoff with jitter on uploads.",
                     body="Changed to jitter. ERR_UPLOAD_TIMEOUT triggers a retry.")
        write_file(path, mem)
        wait_for(lambda: brain.db.get_node(target["id"])["summary"].startswith("Linear"))
        assert target["id"] in [r["id"] for r in brain.search_index("ERR_UPLOAD_TIMEOUT")]

        path.unlink()
        wait_for(lambda: brain.db.get_node(target["id"]) is None)

    assert brain.search_index("ERR_UPLOAD_TIMEOUT") == [] or target["id"] not in [
        r["id"] for r in brain.search_index("ERR_UPLOAD_TIMEOUT")
    ]
    assert brain.traverse_graph(source["id"]) == []  # dangling link is ignored
    assert brain.read_memory([target["id"]])[0]["error"] == "not found"


def test_unchanged_file_is_noop(brain):
    target, _ = _setup(brain)
    counts = brain.db.index_file(Path(target["filepath"]))
    assert counts["unchanged"] == 1 and counts["indexed"] == 0
