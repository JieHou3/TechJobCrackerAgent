"""Local role evidence shared by the matrix and inbox."""

import re

from .source_catalog import ROLE_TITLES


def terms(values):
    return re.compile(r"\b(?:" + "|".join(re.escape(v).replace(r"\ ", r"[\s/-]+") for v in values) + r")\b", re.I)


TITLE = {name: terms(values) for name, values in ROLE_TITLES.items()}
TECH = re.compile(r"\b(?:engineer(?:ing)?|scientist|research(?:er)?|developer|analyst|analytics)\b", re.I)
OTHER = re.compile(r"\b(?:recruit(?:ing|er)|sales|marketing|talent acquisition|writer|account executive)\b", re.I)
VERB = re.compile(r"\b(?:build|develop|deploy|design|train|implement|optimize|maintain|evaluate)(?:s|ing)?\b", re.I)
OBJECTS = {
    "ai": terms(("machine learning models", "ML models", "LLMs", "model inference", "deep learning models")),
    "industrial": terms(("wafer yield", "semiconductor processes", "manufacturing processes", "process controls")),
    "applied": terms(("statistical models", "causal inference", "predictive models", "A/B tests")),
    "data_platform": terms(("data pipelines", "ETL pipelines", "data warehouses", "data platforms")),
}


def roles(title, description=""):
    """Return family -> evidence. Empty quote denotes a title match."""
    result = {key: "" for key, pattern in TITLE.items() if pattern.search(title)}
    if not description or not TECH.search(title) or OTHER.search(title) or result:
        return result
    for line in re.split(r"(?<=[.!?])\s+|\n", description):
        verb = VERB.search(line)
        if not verb:
            continue
        for key, pattern in OBJECTS.items():
            if key not in result and pattern.search(line, verb.end(), verb.end() + 120):
                result[key] = line[max(0, verb.start() - 100) : verb.end() + 220].strip()
    return result
