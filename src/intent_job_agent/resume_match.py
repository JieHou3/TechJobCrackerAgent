"""Local evidence matching. No model, network, or generated claims."""

import hashlib
import json
import re


def read_library(directory):
    file = directory / "library.json"
    if directory.is_symlink() or file.is_symlink():
        raise ValueError("Invalid library")
    library = json.loads(file.read_text(encoding="utf-8"))
    for key, item in library["projects"].items():
        if not item["source"] or not item["terms"] or not key.isidentifier():
            raise ValueError("Missing evidence")
    return library


def verified(directory, entry):
    path = directory / entry["file"]
    if path.parent != directory or path.is_symlink() or not path.is_file():
        raise ValueError("Invalid template")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError("Template changed")
    return data.decode("utf-8")


def match(library, job):
    title = job.get("title") or ""
    body = title + " " + (job.get("description") or "")

    def found(term, text=body):
        return bool(re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text, re.I))

    scores = {k: sum(4 * found(t, title) + found(t) for t in terms) for k, terms in library["tracks"].items()}
    projects = library["projects"]
    matches = {k: [t for t in item["terms"] if found(t)] for k, item in projects.items()}
    if not any(scores.values()) and not any(
        term.casefold() not in {"python", "sql", "api"} for terms in matches.values() for term in terms
    ):
        raise ValueError("No matching evidence")
    for key, items in matches.items():
        track = projects[key].get("track")
        if track in scores and items:
            scores[track] += 1
    if not any(scores.values()):
        raise ValueError("Unknown track")
    track = max(scores, key=scores.get)
    terms = {t.casefold() for items in matches.values() for t in items}
    gaps = [
        t
        for t in library.get("watch", ["Spark", "Java", "Hadoop", "Flink", "C++", "Kafka"])
        if found(t) and t.casefold() not in terms
    ]

    def relevance(key):
        hits = matches[key]
        direct = sum(found(t, title) for t in hits)
        specific = sum(t.casefold() not in {"python", "api", "sql"} for t in hits)
        return (-direct, -specific, -len(hits), projects[key].get("track") != track)

    order = sorted(matches, key=relevance)
    return dict(
        track=track,
        order=order,
        matches=matches,
        missing=gaps,
        sources={k: projects[k]["source"] for k in projects},
        scores=scores,
    )
