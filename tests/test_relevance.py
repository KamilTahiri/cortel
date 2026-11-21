"""Search relevance gate and identifier boost. The calibration checks need the real
bge-small-en-v1.5 model (its cosine baseline is ~0.5-0.6 for any text); they are skipped
with the hash embedder, which gets its own lexical floor test."""

import pytest

from second_brain.embeddings import FastEmbedEmbedder, HashEmbedder

DOCS = {
    "auth": ("Authenticate API clients with short-lived JWT access tokens", "architecture",
             "Users sign in once, receive a 15 minute JWT and a rotating refresh token.", ["auth", "security"]),
    "oom": ("Fix crash ERR_ASSET_0x7F when importing huge textures", "bugfix",
            "Importer crashed with ERR_ASSET_0x7F on textures above 8k; now streams in tiles.",
            ["textures", "importer"]),
    "fts": ("Use SQLite FTS5 for asset metadata", "decision",
            "Asset metadata lives in SQLite FTS5 instead of an in-memory dict.", ["sqlite", "performance"]),
    "release": ("Release checklist", "workflow",
                "Tag the release, build installers, smoke-test on a clean VM.", ["release"]),
    "lunch": ("Team lunch rotation", "note", "Every Friday a different person picks the restaurant.", ["social"]),
    "backoff": ("Retry uploads with backoff", "decision", "Uploads retry with exponential backoff.", ["uploads"]),
    "msix": ("Claude desktop MSIX AppData virtualization", "bugfix",
             "Processes started from the Claude desktop app redirect files under LOCALAPPDATA to a package folder.",
             ["windows", "msix"]),
    # Generic importer noise that semantically competes with the exact error-code memory.
    "crash": ("Import pipeline crashes on large textures", "note",
              "Texture importer runs out of memory on 8k images.", ["importer"]),
    "codes": ("Importer error handling", "note", "Importer surfaces asset errors to the user with codes.",
              ["importer"]),
    "lock": ("Retry locked database writes", "decision", "Writes retry three times when SQLite is busy.",
             ["sqlite"]),
}

NONSENSE = ["qwertyuiop zxcvbnm", "asdf jkl", "lorem ipsum dolor sit amet", "xyzzy plugh", "foo bar baz",
            "blorp snarf wibble", "12345 67890", "kubernetes helm chart rollout", "best pasta carbonara recipe",
            "how to tune a guitar", "medieval french poetry", "dog grooming tips", "world cup final score"]

PARAPHRASES = [  # no keyword overlap with the target memory
    ("how do people log in to the service?", "auth"),
    ("program runs out of RAM loading big images", "oom"),
    ("steps before shipping a new version", "release"),
    ("who chooses where we eat on fridays", "lunch"),
    ("what happens when a file transfer fails", "backoff"),
    ("files written by the agent end up in a different folder", "msix"),
    ("user session expiry", "auth"),
]


@pytest.fixture
def corpus(brain):
    ids = {}
    for key, (title, mtype, summary, tags) in DOCS.items():
        source_ref = ["src/second_brain/database.py"] if key == "lock" else None
        ids[key] = brain.write_memory(title, mtype, "P", summary, "Body.", tags=tags, source_ref=source_ref)["id"]
    return ids


@pytest.fixture
def real_model(embedder):
    if not isinstance(embedder, FastEmbedEmbedder):
        pytest.skip("relevance calibration needs the real fastembed model")
    return embedder


@pytest.mark.parametrize("query", NONSENSE)
def test_unrelated_queries_return_nothing_with_real_model(brain, corpus, real_model, query):
    assert brain.search_index(query) == []


@pytest.mark.parametrize("query,target", PARAPHRASES)
def test_paraphrases_still_found_with_real_model(brain, corpus, real_model, query, target):
    ids = [r["id"] for r in brain.search_index(query)]
    assert corpus[target] in ids[:3], (query, ids)


def test_exact_error_code_ranks_first_among_semantic_competitors(brain, corpus):
    for query in ("importer crash ERR_ASSET_0x7F", "ERR_ASSET_0x7F texture import crash",
                  "why does the importer fail with ERR_ASSET_0x7F?"):
        assert brain.search_index(query)[0]["id"] == corpus["oom"], query


def test_file_path_ranks_first(brain, corpus):
    for query in ("src/second_brain/database.py", "retry logic in src/second_brain/database.py"):
        assert brain.search_index(query)[0]["id"] == corpus["lock"], query


def test_identifier_boost_needs_all_identifiers(brain, corpus):
    # No memory contains both identifiers: normal ranking applies, nothing is forced first.
    res = brain.search_index("ERR_ASSET_0x7F src/second_brain/database.py")
    assert {corpus["oom"], corpus["lock"]} <= {r["id"] for r in res[:2]}


def test_hash_embedder_floor_drops_unrelated(settings):
    from second_brain.brain import Brain

    b = Brain(settings, embedder=HashEmbedder())
    try:
        mem = b.write_memory("Retry uploads with backoff", "decision", "P",
                             "Uploads retry with exponential backoff.", "Body.")
        assert b.search_index("qwertyuiop zxcvbnm") == []
        assert b.search_index("uploads backoff")[0]["id"] == mem["id"]
    finally:
        b.close()


def test_stopwords_do_not_turn_questions_into_keyword_hits(brain, corpus, real_model):
    # Every memory contains "the"/"to"/"a"; only content words may produce keyword hits.
    assert brain.search_index("what is the deal with the thing to a") == []
