from __future__ import annotations

import bz2
import hashlib
import json
import random
import re
import shutil
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator, Sequence

ERAS = {
    "meiji": "1912-07-29",
    "taisho": "1926-12-24",
    "showa": "1989-01-07",
    "heisei": "2019-04-30",
    "reiwa": "2025-12-31",
}
DOMAINS = {
    "history": ("歴史", "時代", "戦争", "藩", "幕府", "天皇", "政治家"),
    "geography": ("地理", "都道府県", "市", "町", "村", "山", "川", "島"),
    "science": ("科学", "物理", "化学", "生物", "医学", "数学", "発明"),
    "culture": ("文化", "文学", "作家", "音楽", "映画", "美術", "芸能"),
    "society": ("社会", "経済", "法律", "教育", "企業", "スポーツ"),
}
DATE_RE = re.compile(r"(?<!\d)(?P<year>1[0-9]{3}|20[0-9]{2})年")
LEAD_CLEAN_RE = re.compile(r"<ref\b[^>]*>.*?</ref>|<ref\b[^>]*/>|<!--.*?-->", re.S)
WIKI_MARKUP_RE = re.compile(r"\{\{.*?\}\}|\[\[(?:[^|\]]+\|)?([^\]]+)\]\]|'{2,}|<[^>]+>", re.S)


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def parse_date(value: str) -> date:
    return date.fromisoformat(value)


@dataclass(frozen=True)
class Source:
    title: str
    page_id: int
    revision_id: int
    revision_timestamp: str
    url: str
    license: str = "CC BY-SA 4.0"

    def to_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class Candidate:
    title: str
    description: str
    domain: str
    known_from: str
    score: float
    signals: dict[str, float]
    source: Source

    def to_dict(self) -> dict:
        result = self.__dict__.copy()
        result["source"] = self.source.to_dict()
        return result

    @classmethod
    def from_dict(cls, raw: dict) -> "Candidate":
        raw = raw.copy()
        raw["source"] = Source(**raw["source"])
        return cls(**raw)


def dump_url(dump_date: str, filename: str | None = None) -> str:
    name = filename or f"jawiki-{dump_date}-pages-articles-multistream.xml.bz2"
    return f"https://dumps.wikimedia.org/jawiki/{dump_date}/{name}"


def download_dump(
    dump_date: str,
    output_dir: Path,
    *,
    url: str | None = None,
    expected_sha256: str | None = None,
) -> Path:
    """Download a dump atomically and write a reproducibility manifest."""
    output_dir.mkdir(parents=True, exist_ok=True)
    source_url = url or dump_url(dump_date)
    destination = output_dir / Path(source_url).name
    partial = destination.with_suffix(destination.suffix + ".part")
    if source_url.startswith("file://"):
        shutil.copyfile(Path(source_url[7:]), partial)
    else:
        request = urllib.request.Request(source_url, headers={"User-Agent": "wikipedia-era-benchmark/0.1"})
        with urllib.request.urlopen(request, timeout=120) as response, partial.open("wb") as target:
            shutil.copyfileobj(response, target)
    actual = sha256_file(partial)
    if expected_sha256 and actual.lower() != expected_sha256.lower():
        partial.unlink(missing_ok=True)
        raise ValueError(f"SHA256 mismatch: expected {expected_sha256}, got {actual}")
    partial.replace(destination)
    manifest = {
        "schema_version": "1.0",
        "project": "jawiki",
        "dump_date": dump_date,
        "source_url": source_url,
        "filename": destination.name,
        "bytes": destination.stat().st_size,
        "sha256": actual,
        "downloaded_at": datetime.now(timezone.utc).isoformat(),
    }
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return destination


def _open_dump(path: Path):
    return bz2.open(path, "rb") if path.suffix == ".bz2" else path.open("rb")


def iter_pages(path: Path) -> Iterator[dict]:
    """Stream pages from a MediaWiki XML dump without retaining the tree."""
    with _open_dump(path) as source:
        for _event, element in ET.iterparse(source, events=("end",)):
            if element.tag.rsplit("}", 1)[-1] != "page":
                continue
            children = {child.tag.rsplit("}", 1)[-1]: child for child in element}
            revision = children.get("revision")
            if revision is None:
                element.clear()
                continue
            rev_children = {child.tag.rsplit("}", 1)[-1]: child for child in revision}
            yield {
                "title": children.get("title").text if children.get("title") is not None else "",
                "page_id": int(children.get("id").text or 0) if children.get("id") is not None else 0,
                "revision_id": int(rev_children.get("id").text or 0) if rev_children.get("id") is not None else 0,
                "timestamp": rev_children.get("timestamp").text if rev_children.get("timestamp") is not None else "",
                "text": rev_children.get("text").text or "" if rev_children.get("text") is not None else "",
                "redirect": "redirect" in children,
                "namespace": int(children.get("ns").text or 0) if children.get("ns") is not None else 0,
            }
            element.clear()


def clean_wikitext(text: str) -> str:
    text = LEAD_CLEAN_RE.sub("", text)
    text = WIKI_MARKUP_RE.sub(lambda m: m.group(1) or "", text)
    return re.sub(r"\s+", " ", text).strip()


def classify_domain(title: str, text: str) -> tuple[str, float]:
    haystack = f"{title} {text[:2500]}"
    counts = {domain: sum(haystack.count(keyword) for keyword in words) for domain, words in DOMAINS.items()}
    domain, count = max(counts.items(), key=lambda item: (item[1], item[0]))
    return (domain, min(1.0, 0.35 + count * 0.12)) if count else ("culture", 0.2)


def infer_known_from(text: str, revision_timestamp: str) -> str:
    """Conservative earliest year explicitly stated in the lead.

    Human review must confirm this epistemic date; it is never inferred from the
    dump timestamp, which would leak modern edits into historical cutoffs.
    """
    years = [int(match.group("year")) for match in DATE_RE.finditer(text[:2000])]
    revision_year = int(revision_timestamp[:4]) if revision_timestamp[:4].isdigit() else 9999
    plausible = [year for year in years if 1000 <= year <= revision_year]
    if plausible:
        return f"{min(plausible):04d}-12-31"
    return revision_timestamp[:10] or "9999-12-31"


def score_candidate(title: str, description: str, domain_confidence: float, text: str) -> tuple[float, dict[str, float]]:
    lead_quality = min(1.0, len(description) / 140)
    title_quality = 1.0 if 2 <= len(title) <= 30 and not re.search(r"一覧|曖昧さ回避|の登場人物", title) else 0.0
    links = min(1.0, text[:3000].count("[[") / 12)
    score = 0.4 * lead_quality + 0.25 * title_quality + 0.2 * domain_confidence + 0.15 * links
    signals = {
        "lead_quality": round(lead_quality, 4),
        "title_quality": round(title_quality, 4),
        "domain_confidence": round(domain_confidence, 4),
        "link_density": round(links, 4),
    }
    return round(score, 4), signals


def extract_candidates(dump: Path, output: Path, *, limit: int | None = None) -> int:
    output.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with output.open("w", encoding="utf-8") as target:
        for page in iter_pages(dump):
            if page["namespace"] != 0 or page["redirect"] or not page["title"] or len(page["text"]) < 80:
                continue
            lead = clean_wikitext(page["text"].split("\n==", 1)[0])
            sentences = re.split(r"(?<=[。！？])", lead)
            description = "".join(sentences[:2]).strip()
            if len(description) < 30:
                continue
            domain, confidence = classify_domain(page["title"], page["text"])
            score, signals = score_candidate(page["title"], description, confidence, page["text"])
            candidate = Candidate(
                title=page["title"],
                description=description,
                domain=domain,
                known_from=infer_known_from(page["text"], page["timestamp"]),
                score=score,
                signals=signals,
                source=Source(
                    title=page["title"],
                    page_id=page["page_id"],
                    revision_id=page["revision_id"],
                    revision_timestamp=page["timestamp"],
                    url=f"https://ja.wikipedia.org/?curid={page['page_id']}",
                ),
            )
            target.write(canonical_json(candidate.to_dict()) + "\n")
            count += 1
            if limit is not None and count >= limit:
                break
    return count


def load_candidates(path: Path) -> list[Candidate]:
    with path.open(encoding="utf-8") as source:
        return [Candidate.from_dict(json.loads(line)) for line in source if line.strip()]


def _normalized(text: str) -> str:
    return re.sub(r"[\W_]+", "", text, flags=re.UNICODE).casefold()


def _clue(candidate: Candidate) -> str:
    clue = candidate.description.replace(candidate.title, "この人物・事物")
    clue = re.sub(r"^この人物・事物[（(][^）)]*[）)](?:は|とは)?", "この人物・事物は", clue)
    return clue[:220].rstrip("、。 ") + "。"


def generate_questions(
    candidates: Sequence[Candidate],
    output: Path,
    *,
    per_era: int = 100,
    seed: int = 20261202,
    targets: dict[str, str] | None = None,
) -> list[dict]:
    targets = targets or ERAS
    rng = random.Random(seed)
    selected_ids: set[int] = set()
    records: list[dict] = []
    for era, target_date in targets.items():
        eligible = [
            item for item in candidates
            if item.score >= 0.35 and parse_date(item.known_from) <= parse_date(target_date)
        ]
        eligible.sort(key=lambda item: (-item.score, item.title))
        by_domain: dict[str, list[Candidate]] = defaultdict(list)
        for item in eligible:
            by_domain[item.domain].append(item)
        chosen: list[Candidate] = []
        domains = sorted(DOMAINS)
        while len(chosen) < per_era:
            progressed = False
            for domain in domains:
                while by_domain[domain] and id(by_domain[domain][0]) in selected_ids:
                    by_domain[domain].pop(0)
                if by_domain[domain] and len(chosen) < per_era:
                    item = by_domain[domain].pop(0)
                    chosen.append(item)
                    selected_ids.add(id(item))
                    progressed = True
            if not progressed:
                break
        if len(chosen) < per_era:
            raise ValueError(
                f"{era}: only {len(chosen)} unique eligible candidates; need {per_era}. "
                "Use a larger dump or lower --per-era."
            )
        for index, item in enumerate(chosen, start=1):
            pool = [other.title for other in eligible if other.domain == item.domain and other.title != item.title]
            if len(pool) < 3:
                pool = [other.title for other in eligible if other.title != item.title]
            distractors = rng.sample(sorted(set(pool)), 3)
            choices = distractors + [item.title]
            rng.shuffle(choices)
            qid = f"{era}-{index:04d}"
            records.append({
                "schema_version": "1.0",
                "id": qid,
                "era": era,
                "target_date": target_date,
                "domain": item.domain,
                "prompt": f"次の説明に当てはまる名称を答えてください。{_clue(item)}",
                "answer": item.title,
                "accepted_answers": [item.title],
                "multiple_choice": {
                    "prompt": f"次の説明に当てはまるものを選んでください。{_clue(item)}",
                    "choices": choices,
                    "answer_index": choices.index(item.title),
                },
                "known_from": item.known_from,
                "candidate_score": item.score,
                "source": item.source.to_dict(),
                "attribution": {
                    "text": f"「{item.source.title}」の要約を基に作成",
                    "license": "CC BY-SA 4.0",
                    "url": item.source.url,
                    "revision_id": item.source.revision_id,
                },
                "review": {"reviewer_1": None, "reviewer_2": None, "status": "pending"},
            })
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as target:
        for record in records:
            target.write(canonical_json(record) + "\n")
    return records


def read_jsonl(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def validate_records(records: Sequence[dict], *, require_reviews: bool = False) -> list[str]:
    errors: list[str] = []
    ids: set[str] = set()
    fingerprints: dict[str, str] = {}
    required = {
        "schema_version", "id", "era", "target_date", "domain", "prompt", "answer",
        "accepted_answers", "multiple_choice", "known_from", "source", "attribution", "review",
    }
    for number, record in enumerate(records, 1):
        prefix = f"line {number}"
        missing = required - record.keys()
        if missing:
            errors.append(f"{prefix}: missing {sorted(missing)}")
            continue
        if record["id"] in ids:
            errors.append(f"{prefix}: duplicate id {record['id']}")
        ids.add(record["id"])
        try:
            if parse_date(record["known_from"]) > parse_date(record["target_date"]):
                errors.append(f"{prefix}: future leak known_from={record['known_from']}")
        except (TypeError, ValueError):
            errors.append(f"{prefix}: invalid ISO date")
        fingerprint = _normalized(record["prompt"])
        if fingerprint in fingerprints:
            errors.append(f"{prefix}: duplicate prompt with {fingerprints[fingerprint]}")
        fingerprints[fingerprint] = record["id"]
        mcq = record["multiple_choice"]
        choices = mcq.get("choices", [])
        if len(choices) != 4 or len(set(choices)) != 4:
            errors.append(f"{prefix}: multiple choice must have four unique choices")
        elif not 0 <= mcq.get("answer_index", -1) < 4 or choices[mcq["answer_index"]] != record["answer"]:
            errors.append(f"{prefix}: answer_index does not identify answer")
        if _normalized(record["answer"]) in _normalized(record["prompt"]):
            errors.append(f"{prefix}: answer appears in prompt")
        review = record["review"]
        if require_reviews and (
            review.get("status") != "approved"
            or not review.get("reviewer_1")
            or not review.get("reviewer_2")
            or review.get("reviewer_1") == review.get("reviewer_2")
        ):
            errors.append(f"{prefix}: two distinct approvals required")
    return errors


def quality_report(records: Sequence[dict]) -> dict:
    errors = validate_records(records)
    domain_counts = Counter(record.get("domain") for record in records)
    era_counts = Counter(record.get("era") for record in records)
    reviewed = sum(record.get("review", {}).get("status") == "approved" for record in records)
    scores = [float(record.get("candidate_score", 0)) for record in records]
    return {
        "questions": len(records),
        "valid": not errors,
        "validation_errors": len(errors),
        "future_leaks": sum("future leak" in error for error in errors),
        "duplicate_errors": sum("duplicate" in error for error in errors),
        "review_coverage": round(reviewed / len(records), 4) if records else 0,
        "mean_candidate_score": round(sum(scores) / len(scores), 4) if scores else 0,
        "era_counts": dict(sorted(era_counts.items())),
        "domain_counts": dict(sorted(domain_counts.items())),
    }


def baseline(records: Sequence[dict], *, seed: int = 0) -> dict:
    """Evaluate reproducible random and majority-choice baselines."""
    rng = random.Random(seed)
    total = len(records)
    random_correct = 0
    majority_correct = 0
    answer_positions = Counter(record["multiple_choice"]["answer_index"] for record in records)
    majority_position = answer_positions.most_common(1)[0][0] if answer_positions else 0
    for record in records:
        correct = record["multiple_choice"]["answer_index"]
        random_correct += rng.randrange(4) == correct
        majority_correct += majority_position == correct
    return {
        "questions": total,
        "seed": seed,
        "random_choice_accuracy": round(random_correct / total, 4) if total else 0,
        "majority_position": majority_position,
        "majority_position_accuracy": round(majority_correct / total, 4) if total else 0,
        "short_answer_exact_match_empty_baseline": 0.0,
    }


def create_review_batches(records: Sequence[dict], directory: Path, reviewers: Sequence[str]) -> list[Path]:
    if len(reviewers) != 2 or reviewers[0] == reviewers[1]:
        raise ValueError("exactly two distinct reviewer identifiers are required")
    directory.mkdir(parents=True, exist_ok=True)
    outputs = []
    for reviewer in reviewers:
        path = directory / f"{reviewer}.jsonl"
        with path.open("w", encoding="utf-8") as target:
            for record in records:
                task = {
                    "id": record["id"],
                    "reviewer": reviewer,
                    "decision": None,
                    "checks": {
                        "correct": None,
                        "known_by_target_date": None,
                        "unambiguous": None,
                        "distractors_plausible": None,
                        "attribution_verified": None,
                    },
                    "notes": "",
                }
                target.write(canonical_json(task) + "\n")
        outputs.append(path)
    return outputs


def merge_reviews(dataset: Path, review_paths: Sequence[Path], output: Path) -> list[dict]:
    records = read_jsonl(dataset)
    reviews: dict[str, list[dict]] = defaultdict(list)
    for path in review_paths:
        for review in read_jsonl(path):
            reviews[review["id"]].append(review)
    for record in records:
        item_reviews = reviews.get(record["id"], [])
        approvals = [
            review for review in item_reviews
            if review.get("decision") == "approve" and all(review.get("checks", {}).values())
        ]
        names = [review["reviewer"] for review in approvals]
        record["review"] = {
            "reviewer_1": names[0] if len(names) > 0 else None,
            "reviewer_2": names[1] if len(names) > 1 and names[1] != names[0] else None,
            "status": "approved" if len(set(names)) >= 2 else "changes_requested",
        }
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as target:
        for record in records:
            target.write(canonical_json(record) + "\n")
    return records
