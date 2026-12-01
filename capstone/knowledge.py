"""RAG for the ABC Consulting review tool: a Chroma vector database over ABC's
career framework and training catalog.

Two collections:
  framework - one chunk per level of the career ladder, per level of each track,
              plus the rating scale and the company profile
  catalog   - one entry per training-catalog row

The index is rebuilt automatically whenever a source file changes.
"""

import csv
import hashlib
import re
import threading
from pathlib import Path

import chromadb
from chromadb.config import Settings
from chromadb.utils.embedding_functions import DefaultEmbeddingFunction

HERE = Path(__file__).resolve().parent
ABC_DIR = HERE / "abc-consulting"
DB_DIR = HERE / "chroma_db"
HASH_FILE = DB_DIR / "source-hash.txt"

LEVELS = ["Analyst", "Consultant", "Senior Consultant", "Manager", "Senior Manager", "Principal", "Partner"]
TRACK_FILES = {
    "Operations Research": "operations-research.md",
    "Data Science": "data-science.md",
    "Economics": "economics.md",
    "Statistics": "statistics.md",
}
CATALOG_FILE = ABC_DIR / "training-catalog.csv"


def track_key(track: str) -> str:
    """Metadata key that marks a catalog item as suitable for a track."""
    return "t_" + re.sub(r"\W+", "_", track.lower())


# ---------------------------------------------------------------- building

def _source_files() -> list[Path]:
    return sorted(p for p in ABC_DIR.rglob("*") if p.is_file())


def _source_hash() -> str:
    h = hashlib.sha256()
    for p in _source_files():
        h.update(str(p.relative_to(ABC_DIR)).encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def _sections(text: str) -> list[tuple[str, str]]:
    """Split markdown into (## heading, body) pairs."""
    parts = re.split(r"^## ", text, flags=re.M)
    return [(p.split("\n", 1)[0].strip(), p.split("\n", 1)[1].strip()) for p in parts[1:]]


def _framework_chunks() -> list[tuple[str, str, dict]]:
    chunks = []
    ladder = (ABC_DIR / "career-ladder.md").read_text(encoding="utf-8")
    for heading, body in _sections(ladder):
        if heading in LEVELS:
            chunks.append((f"ladder-{heading}", f"ABC career ladder – {heading} – consulting skills\n{body}",
                           {"kind": "ladder", "level": heading, "level_idx": LEVELS.index(heading), "source": "career-ladder.md"}))
    for track, fname in TRACK_FILES.items():
        text = (ABC_DIR / "tracks" / fname).read_text(encoding="utf-8")
        for heading, body in _sections(text):
            level = heading.split("–", 1)[-1].strip()
            if level in LEVELS:
                chunks.append((f"track-{track}-{level}", f"{track} track – {level} – technical skills\n{body}",
                               {"kind": "track", "track": track, "level": level, "level_idx": LEVELS.index(level),
                                "source": f"tracks/{fname}"}))
    for kind, fname in [("rating", "rating-scale.md"), ("company", "company-profile.md")]:
        chunks.append((kind, (ABC_DIR / fname).read_text(encoding="utf-8"), {"kind": kind, "source": fname}))
    return chunks


def _catalog_rows() -> list[dict]:
    with CATALOG_FILE.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


_CLIENT = None
_LOCK = threading.RLock()  # one shared Chroma client, used by one thread at a time (web page, evaluation)


def _client() -> chromadb.ClientAPI:
    global _CLIENT
    with _LOCK:
        if _CLIENT is None:
            _CLIENT = chromadb.PersistentClient(path=str(DB_DIR), settings=Settings(anonymized_telemetry=False))
        return _CLIENT


def _collection(client, name: str):
    return client.get_or_create_collection(name, embedding_function=DefaultEmbeddingFunction())


def _locked(fn):
    def wrapper(*args, **kwargs):
        with _LOCK:
            return fn(*args, **kwargs)
    wrapper.__name__, wrapper.__doc__ = fn.__name__, fn.__doc__
    return wrapper


@_locked
def build_index() -> None:
    """(Re)build both collections from the files in abc-consulting/."""
    client = _client()
    for name in ("framework", "catalog"):
        if name in [c.name for c in client.list_collections()]:
            client.delete_collection(name)

    fw = _collection(client, "framework")
    chunks = _framework_chunks()
    fw.add(ids=[c[0] for c in chunks], documents=[c[1] for c in chunks], metadatas=[c[2] for c in chunks])

    cat = _collection(client, "catalog")
    rows = _catalog_rows()
    docs, metas = [], []
    for r in rows:
        docs.append(f"{r['title']} ({r['provider']}, {r['kind']}). Builds: {r['skills'].replace('|', ', ')}. "
                    f"For: {r['tracks'].replace('|', ', ')}; levels {r['min_level']} to {r['max_level']}.")
        meta = {k: r[k] for k in ("id", "title", "provider", "kind", "tracks", "min_level", "max_level", "skills", "url")}
        meta.update(cost_usd=float(r["cost_usd"]), hours=float(r["hours"]),
                    min_idx=LEVELS.index(r["min_level"]), max_idx=LEVELS.index(r["max_level"]),
                    all_tracks=r["tracks"] == "all")
        for track in TRACK_FILES:
            meta[track_key(track)] = r["tracks"] == "all" or track in r["tracks"].split("|")
        metas.append(meta)
    cat.add(ids=[r["id"] for r in rows], documents=docs, metadatas=metas)

    HASH_FILE.write_text(_source_hash(), encoding="utf-8")


@_locked
def ensure_index() -> None:
    """Build the index if it is missing or the source files changed."""
    if not HASH_FILE.exists() or HASH_FILE.read_text(encoding="utf-8") != _source_hash():
        build_index()


# ---------------------------------------------------------------- retrieval

@_locked
def _get(where: dict) -> list[dict]:
    res = _collection(_client(), "framework").get(where=where)
    return [{"id": i, "text": d, **m} for i, d, m in zip(res["ids"], res["documents"], res["metadatas"])]


@_locked
def framework_for(level: str, track: str) -> list[dict]:
    """The ladder chunk and the track chunk for one level."""
    return _get({"$and": [{"kind": "ladder"}, {"level": level}]}) + \
           _get({"$and": [{"kind": "track"}, {"track": track}, {"level": level}]})


@_locked
def policy_chunks() -> list[dict]:
    """The rating scale and company profile."""
    return _get({"kind": {"$in": ["rating", "company"]}})


@_locked
def nearest_benchmarks(role: str, track: str, n: int = 3) -> list[dict]:
    """Semantic search: the ABC level descriptions closest to a role outside the ladder."""
    col = _collection(_client(), "framework")
    res = col.query(query_texts=[role], n_results=n,
                    where={"$or": [{"kind": "ladder"}, {"$and": [{"kind": "track"}, {"track": track}]}]})
    return [{"id": i, "text": d, **m} for i, d, m in zip(res["ids"][0], res["documents"][0], res["metadatas"][0])]


@_locked
def catalog_candidates(query: str, track: str, level_idx: int, n: int = 8) -> list[dict]:
    """Semantic search of the catalog for one skills gap, limited to items for the
    employee's track that are not below their current level. Sorted free first."""
    col = _collection(_client(), "catalog")
    res = col.query(query_texts=[query], n_results=n,
                    where={"$and": [{track_key(track): True}, {"max_idx": {"$gte": level_idx}}]})
    items = [dict(m) for m in res["metadatas"][0]]
    return sorted(items, key=lambda m: (m["cost_usd"], not m["id"].startswith("ABC")))


def catalog_by_id() -> dict[str, dict]:
    """Every catalog row, keyed by id (read straight from the CSV)."""
    return {r["id"]: {**r, "cost_usd": float(r["cost_usd"]), "hours": float(r["hours"])} for r in _catalog_rows()}


if __name__ == "__main__":
    build_index()
    print(f"Built index in {DB_DIR}")
