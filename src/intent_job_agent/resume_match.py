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
    description = job.get("description") or ""
    grouped = "track_projects" in library
    body = title + " " + description

    def found(term, text=None):
        if text is None:
            if grouped:
                return found(term, title) or found(term, description)
            text = body
        return bool(re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text, re.I))

    projects = library["projects"]
    if grouped:
        groups = library["track_projects"]
        if not isinstance(groups, dict) or groups.keys() != library["tracks"].keys():
            raise ValueError("Missing project groups")
        ranks = {
            k: (sum(found(t, title) for t in terms), sum(found(t) for t in terms))
            for k, terms in library["tracks"].items()
        }
        best = max(ranks.values(), default=(0, 0))
        winners = [k for k in ranks if ranks[k] == best]
        if best == (0, 0) or len(winners) != 1:
            raise ValueError("Review track")
        track = winners[0]
        seen = set()
        for group, ids in groups.items():
            if not isinstance(ids, list) or not ids:
                raise ValueError("Empty track")
            for key in ids:
                if (
                    not isinstance(key, str)
                    or key in seen
                    or key not in projects
                    or projects[key].get("track", group) != group
                ):
                    raise ValueError("Invalid track selection")
                seen.add(key)
        projects = {k: projects[k] for k in groups[track]}
        weights = 1 + max(len(terms) for terms in library["tracks"].values())
        scores = {k: n * weights + total for k, (n, total) in ranks.items()}
    matches = {k: [t for t in item["terms"] if found(t)] for k, item in projects.items()}
    if not grouped:
        scores = {k: sum(4 * found(t, title) + found(t) for t in terms) for k, terms in library["tracks"].items()}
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
