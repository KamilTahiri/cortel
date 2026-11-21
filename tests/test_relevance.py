"""Search relevance gate, keyword coverage and identifier boost.

The calibration checks need the real default model (paraphrase-multilingual-MiniLM-L12-v2)
and are skipped with the hash embedder, which gets its own lexical floor test. The queries
here are a held-out set: worded differently from the calibration corpus used to pick the
thresholds in embeddings.RELEVANCE."""

import pytest

from second_brain.config import DEFAULT_MODEL
from second_brain.embeddings import FastEmbedEmbedder, HashEmbedder

DOCS = {
    # English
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
    # Generic importer noise that competes with the exact error-code memory.
    "crash": ("Import pipeline crashes on large textures", "note",
              "Texture importer runs out of memory on 8k images.", ["importer"]),
    "codes": ("Importer error handling", "note", "Importer surfaces asset errors to the user with codes.",
              ["importer"]),
    "lock": ("Retry locked database writes", "decision", "Writes retry three times when SQLite is busy.",
             ["sqlite"]),
    # Dutch
    "factuur": ("Facturatie draait elke nacht als batchjob", "workflow",
                "Facturen worden om 02:00 aangemaakt en per e-mail verstuurd; mislukte verzendingen gaan naar "
                "een herhaalwachtrij.", ["facturatie", "batch"]),
    "wachtzaal": ("Wachtzaaltickets krijgen een volgnummer per locatie", "decision",
                  "Elke vestiging heeft een eigen teller die om middernacht reset, zodat nummers kort blijven.",
                  ["wachtzaal", "tickets"]),
    "privacy": ("Persoonsgegevens worden na zeven jaar verwijderd", "decision",
                "Volgens de bewaartermijn uit de AVG ruimen we klantdossiers automatisch op.", ["avg", "privacy"]),
    "btw": ("BTW-tarieven komen uit een configuratietabel", "decision",
            "Het hoge en lage tarief staan niet hardcoded maar in de database, zodat een wetswijziging geen "
            "deploy vereist.", ["btw", "configuratie"]),
    "betaling": ("iDEAL-betalingen bevestigen via webhook", "bugfix",
                 "De status van een betaling wordt pas definitief na de webhook van de betaalprovider, niet na "
                 "de redirect.", ["betalingen", "ideal"]),
    # Mixed NL/EN
    "cache": ("Redis cache voor de wachtzaal-API", "architecture",
              "De endpoint met actuele wachttijden wordt 30 seconden gecachet in Redis om de database te ontlasten.",
              ["redis", "cache", "wachtzaal"]),
    "deploy": ("Deploy naar Azure via GitHub Actions", "workflow",
               "Elke merge naar main triggert een pipeline die de container bouwt en naar de staging slot pusht.",
               ["azure", "ci"]),
    "locale": ("Datumnotatie: always store UTC, render in Europe/Amsterdam", "decision",
               "Timestamps worden in UTC opgeslagen en pas in de frontend naar Nederlandse tijd omgezet.",
               ["timezone", "i18n"]),
}

NONSENSE = [
    # English nonsense / off-topic
    "qwertyuiop zxcvbnm", "lorem ipsum dolor sit amet", "xyzzy plugh", "foo bar baz",
    "best pasta carbonara recipe", "how to tune a guitar", "medieval french poetry", "dog grooming tips",
    # Dutch nonsense / off-topic
    "blaat blaat", "kwak kwek kwik", "recept voor erwtensoep", "wat is het weer morgen",
    "hoe snoei ik een rozenstruik", "gedichten over de zee", "beste fietsroute naar zandvoort",
    # long query whose only overlap is one generic word ("model")
    "second brain embedding model threshold calibration benchmark",
    # Dutch function words only: every Dutch memory contains them
    "wat is de", "hoe werkt het en wat doen we dan",
]

PARAPHRASES = [  # held-out wording; little or no keyword overlap with the target memory
    # EN -> EN
    ("how do people log in to the service?", "auth"),
    ("program runs out of RAM loading big images", "oom"),
    ("who picks the place we eat at on fridays", "lunch"),
    ("files the agent writes end up in some other folder", "msix"),
    # NL -> NL
    ("wanneer gaan de facturen de deur uit", "factuur"),
    ("waarom blijven de nummers van wachtenden kort", "wachtzaal"),
    ("hoe lang houden we gegevens van klanten", "privacy"),
    ("is een betaling geslaagd na terugkeer naar de site", "betaling"),
    # cross-lingual
    ("how long are customer records kept", "privacy"),
    ("where are tax percentages configured", "btw"),
    ("hoe melden gebruikers zich aan", "auth"),
    # mixed NL/EN
    ("cache voor wachttijden in de API", "cache"),
    ("welke tijdzone voor timestamps", "locale"),
    ("container pipeline naar staging", "deploy"),
]

KNOWN_MISSES = [
    # English paraphrase the multilingual model scores at ~0.27 (bge-small: 0.66). Kept visible
    # so a future model or threshold change that recovers it shows up as XPASS.
    ("what happens when a file transfer fails", "backoff"),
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
    if not isinstance(embedder, FastEmbedEmbedder) or embedder.name != DEFAULT_MODEL:
        pytest.skip("relevance calibration needs the real default fastembed model")
    return embedder


@pytest.mark.parametrize("query", NONSENSE)
def test_unrelated_queries_return_nothing_with_real_model(brain, corpus, real_model, query):
    assert brain.search_index(query) == []


@pytest.mark.parametrize("query,target", PARAPHRASES)
def test_paraphrases_found_with_real_model(brain, corpus, real_model, query, target):
    ids = [r["id"] for r in brain.search_index(query)]
    assert corpus[target] in ids[:3], (query, ids)


@pytest.mark.parametrize("query,target", KNOWN_MISSES)
@pytest.mark.xfail(reason="documented model limitation, see KNOWN_MISSES", strict=False)
def test_known_misses(brain, corpus, real_model, query, target):
    assert corpus[target] in [r["id"] for r in brain.search_index(query)][:3]


@pytest.mark.parametrize("query,target", [
    ("facturatie", "factuur"),                        # single Dutch domain term
    ("wachtzaaltickets volgnummer", "wachtzaal"),
    ("Redis wachtzaal", "cache"),                     # mixed NL/EN keywords
    ("Alembic facturatie", None),                     # no memory mentions Alembic
])
def test_dutch_and_mixed_keywords(brain, corpus, query, target):
    ids = [r["id"] for r in brain.search_index(query)]
    if target is None:
        assert corpus["factuur"] in ids  # half the words match: still a keyword hit
    else:
        # top 2: "Redis wachtzaal" legitimately ties with the wachtzaal-ticket memory
        assert corpus[target] in ids[:2], (query, ids)


def test_exact_error_code_ranks_first_among_semantic_competitors(brain, corpus):
    for query in ("importer crash ERR_ASSET_0x7F", "ERR_ASSET_0x7F texture import crash",
                  "why does the importer fail with ERR_ASSET_0x7F?", "waarom crasht de importer met ERR_ASSET_0x7F"):
        assert brain.search_index(query)[0]["id"] == corpus["oom"], query


def test_file_path_ranks_first(brain, corpus):
    for query in ("src/second_brain/database.py", "retry logic in src/second_brain/database.py"):
        assert brain.search_index(query)[0]["id"] == corpus["lock"], query


def test_identifier_boost_needs_all_identifiers(brain, corpus):
    # No memory contains both identifiers: normal ranking applies, nothing is forced first,
    # and each memory holding one of them survives the keyword-coverage gate.
    res = brain.search_index("ERR_ASSET_0x7F src/second_brain/database.py")
    assert {corpus["oom"], corpus["lock"]} <= {r["id"] for r in res[:2]}


def test_keyword_hits_on_long_queries_need_half_the_words(brain, corpus, real_model):
    # (real model: the lexical hash embedder would itself vouch for the shared word)
    # 6 content words, the release memory shares only "release": dropped unless semantically close.
    ids = [r["id"] for r in brain.search_index("quantum chromodynamics lattice simulation release notes")]
    assert corpus["release"] not in ids
    # 3 of 4 content words match: kept.
    assert corpus["release"] in [r["id"] for r in brain.search_index("release checklist clean VM")]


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
    # Every memory contains "the"/"to"/"de"/"het"; only content words may produce keyword hits.
    assert brain.search_index("what is the deal with the thing to a") == []
    assert brain.search_index("wat is het nu met de dingen van een") == []
