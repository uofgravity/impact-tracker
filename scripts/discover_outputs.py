#!/usr/bin/env python3
"""Find outputs by group members that aren't in data/outputs/ yet.

Everyone in data/people/*.yaml with an `orcid` (or a `links.inspire` BAI) is
searched for in, in this order:

  INSPIRE-HEP   papers, including collaboration papers
  DataCite      datasets and software with a DOI (including Zenodo)
  ORCID         anything else listed on their ORCID record

Only outputs dated while a person was in the group count (from `joined` until
`left`, plus a grace period for papers that appear after someone leaves).
Without a `joined` date there is no earliest date: use --since to limit the
search.
Anything already tracked, or listed in data/discovery/ignored.yaml, is
skipped. Each remaining output is written to data/outputs/<id>.yaml with
`group_authors` filled in. Review the result before committing it - the
scheduled workflow does this through a pull request.

Examples:
  python scripts/discover_outputs.py --dry-run
  python scripts/discover_outputs.py --person jane-smith --since 2025-01-01
"""
import argparse
import datetime
import glob
import os
import re
import sys
from urllib.parse import quote

import requests
import yaml

import add_output
import identifiers
import people_match
import webapi

OUTPUTS_GLOB = "data/outputs/*.yaml"
IGNORE_PATH = "data/discovery/ignored.yaml"

INSPIRE_API = add_output.INSPIRE_API
INSPIRE_FIELDS = ",".join([
    "control_number", "titles", "authors.full_name", "author_count", "collaborations",
    "earliest_date", "preprint_date", "imprints", "dois", "arxiv_eprints",
    "external_system_identifiers", "publication_info",
])
DATACITE_API = "https://api.datacite.org/dois"
ORCID_API = "https://pub.orcid.org/v3.0"
CSL_JSON = "application/vnd.citationstyles.csl+json"

ORCID_TYPES = {
    "journal-article": "publication",
    "conference-paper": "publication",
    "preprint": "publication",
    "book": "publication",
    "book-chapter": "publication",
    "dissertation-thesis": "publication",
    "report": "publication",
    "working-paper": "publication",
    "data-set": "dataset",
    "software": "software",
}
DATACITE_TYPES = {"Dataset": "dataset", "Software": "software"}
SAME_OBJECT_RELATIONS = {"IsVersionOf", "HasVersion", "IsIdenticalTo"}

MAX_ID_LENGTH = 100
MAX_AUTHORS = 10


# --- people -----------------------------------------------------------

def _as_date(value):
    try:
        return datetime.date.fromisoformat(str(value))
    except ValueError:
        return None


def membership_window(person, grace_days, since=None):
    """(first, last) dates an output may have to count for this person.
    Someone with no `joined` date is assumed to have been here all along;
    `last` is None if they're still here. Returns None if `joined` is filled
    in but isn't a date, so that a typo doesn't pull in a whole career."""
    joined = _as_date(person["joined"]) if person.get("joined") else datetime.date.min
    if not joined:
        return None
    left = _as_date(person.get("left"))
    last = left + datetime.timedelta(days=grace_days) if left else None
    return (max(joined, since) if since else joined), last


def in_window(date, window):
    date = _as_date(date)
    first, last = window
    return bool(date) and date >= first and (last is None or date <= last)


# --- candidates ---------------------------------------------------------

class Candidate:
    """One output as seen by one or more services."""

    def __init__(self, output_type, keys, source, fields=None, record=None):
        self.type = output_type
        self.keys = set(keys)
        self.source = source
        self.fields = fields    # publications: add_output.publication_record input
        self.record = record    # datasets/software: a record without an id
        self.people = set()

    @property
    def title(self):
        return (self.record or self.fields or {}).get("title") or ""

    @property
    def created(self):
        return (self.record or self.fields or {}).get("created")

    @property
    def collaborations(self):
        return (self.record or self.fields or {}).get("collaborations")


class Registry:
    """Candidates, indexed so the same output found twice is merged."""

    def __init__(self):
        self.candidates = []
        self.by_key = {}

    def find(self, keys, output_type=None, title=None):
        for key in sorted(keys):
            if key in self.by_key:
                return self.by_key[key]
        key = identifiers.title_key(output_type, title) if title else None
        return self.by_key.get(key)

    def index(self, candidate, keys):
        candidate.keys |= {k for k in keys if not k.startswith("title:")}
        for key in keys:
            self.by_key.setdefault(key, candidate)

    def add(self, candidate):
        existing = self.find(candidate.keys, candidate.type, candidate.title)
        if existing is None:
            self.candidates.append(candidate)
            existing = candidate
        keys = set(candidate.keys)
        title = identifiers.title_key(candidate.type, candidate.title)
        if title:
            keys.add(title)
        self.index(existing, keys)
        return existing


class Report:
    def __init__(self):
        self.problems = []
        self.unsupported = []

    def problem(self, message):
        print(f"warning: {message}", file=sys.stderr)
        self.problems.append(message)


def _get_json(url, **kwargs):
    response = webapi.get(url, **kwargs)
    response.raise_for_status()
    return response.json()


# --- INSPIRE-HEP --------------------------------------------------------

def inspire_candidate(metadata):
    fields = add_output.parse_inspire(metadata)
    keys = set()
    for doi in add_output.inspire_dois(metadata):
        keys |= identifiers.doi_keys(doi)
    for eprint in metadata.get("arxiv_eprints") or []:
        keys |= identifiers.arxiv_keys(eprint.get("value"))
    for field in ("inspire", "ads"):
        if fields.get(field):
            keys.add(f"{field}:{fields[field]}")
    return Candidate("publication", keys, "INSPIRE", fields=fields)


def inspire_bais(person):
    """Every INSPIRE author id to search for: those in `links.inspire`, plus
    that of the profile carrying their ORCID."""
    bais = people_match.person_bais(person)
    orcid = person.get("orcid")
    if not orcid:
        return bais
    hits = _get_json(f"{INSPIRE_API}/authors", params={"q": f"ids.value:{orcid}"})["hits"]["hits"]
    for hit in hits:
        ids = hit.get("metadata", {}).get("ids") or []
        values = {i.get("schema"): i.get("value") for i in ids}
        if values.get("ORCID") == orcid and values.get("INSPIRE BAI"):
            bais.append(values["INSPIRE BAI"])
    return list(dict.fromkeys(bais))


def inspire_works(bai):
    url = f"{INSPIRE_API}/literature"
    params = {"q": f"a {bai}", "size": 100, "sort": "mostrecent", "fields": INSPIRE_FIELDS}
    while url:
        page = _get_json(url, params=params, timeout=120)
        for hit in page["hits"]["hits"]:
            yield hit["metadata"]
        # the `next` link already carries the query
        url, params = page.get("links", {}).get("next"), None


def inspire_lookup(keys):
    """The INSPIRE record for any of these identifiers, or None."""
    terms = []
    for key in sorted(keys):
        kind, value = key.split(":", 1)
        if kind in ("doi", "arxiv"):
            terms.append(f'{kind}:"{value}"')
        elif kind == "inspire":
            terms.append(f"recid:{value}")
    if not terms:
        return None
    page = _get_json(
        f"{INSPIRE_API}/literature",
        params={"q": " or ".join(terms), "size": 1, "fields": INSPIRE_FIELDS},
    )
    hits = page["hits"]["hits"]
    return hits[0]["metadata"] if hits else None


# --- DataCite -----------------------------------------------------------

def datacite_works(orcid):
    url = DATACITE_API
    params = {"query": f"creators.nameIdentifiers.nameIdentifier:*{orcid}", "page[size]": 200}
    while url:
        page = _get_json(url, params=params)
        for item in page["data"]:
            yield item["attributes"]
        url, params = page.get("links", {}).get("next"), None


def _datacite_date(attributes):
    for kind in ("Issued", "Created"):
        for date in attributes.get("dates") or []:
            if date.get("dateType") == kind:
                value = add_output._normalize_date(str(date.get("date", ""))[:10])
                if _as_date(value):
                    return value
    year = attributes.get("publicationYear")
    return f"{year}-01-01" if year else None


def _collaboration_names(names):
    return [n for n in names if re.search(r"\bcollaborations?\b", n, re.IGNORECASE)] or None


def _truncate_authors(names):
    return names[:MAX_AUTHORS] + ["et al."] if len(names) > MAX_AUTHORS else names


def datacite_candidate(versions):
    """One candidate from all the DataCite records for versions of an output."""
    # the "concept" record (the one with versions) represents the whole set
    main = max(versions, key=lambda a: (
        any(r.get("relationType") == "HasVersion" for r in a.get("relatedIdentifiers") or []),
        _datacite_date(a) or "",
    ))
    output_type = DATACITE_TYPES[main["types"]["resourceTypeGeneral"]]

    keys, concept, repo_url = set(), None, None
    for attributes in versions:
        keys |= identifiers.doi_keys(attributes["doi"])
        for related in attributes.get("relatedIdentifiers") or []:
            relation, target = related.get("relationType"), related.get("relatedIdentifier", "")
            if relation in SAME_OBJECT_RELATIONS and related.get("relatedIdentifierType") == "DOI":
                keys |= identifiers.doi_keys(target)
                if relation == "IsVersionOf":
                    concept = target
            if output_type == "software" and relation in ("IsSupplementTo", "IsDerivedFrom", "IsIdenticalTo"):
                repo = identifiers.norm_repo(target)
                if repo:
                    repo_url = f"https://{repo}"
                    keys.add(f"repo:{repo}")

    doi = concept or main["doi"]
    titles = main.get("titles") or [{}]
    title = identifiers.clean_text(titles[0].get("title"))
    names = [c["name"] for c in main.get("creators") or [] if c.get("name")]
    dates = sorted(filter(None, (_datacite_date(a) for a in versions)))
    descriptions = main.get("descriptions") or [{}]
    description = identifiers.clean_text(descriptions[0].get("description"))[:500]
    zenodo = "zenodo." in doi.lower()

    links = {"doi": doi}
    sources = (["zenodo"] if zenodo else []) + ["altmetric"]
    if repo_url:
        links["repo"] = repo_url
        if repo_url.startswith("https://github.com/"):
            sources += ["github_stats", "github_releases"]

    record = {
        "type": output_type,
        "title": title or "TODO: title",
        "description": description or None,
        "authors": _truncate_authors(names) or ["TODO: authors"],
        "collaborations": _collaboration_names(names),
        "created": dates[0] if dates else "TODO: YYYY-MM-DD",
        "tags": [s["subject"] for s in main.get("subjects") or [] if s.get("subject")][:10],
        "links": links,
        "sources": sources,
    }
    if output_type == "dataset" and zenodo:
        record["dataset"] = {"repository": "Zenodo"}
    record = {k: v for k, v in record.items() if v is not None}
    candidate = Candidate(output_type, keys, "DataCite", record=record)
    candidate.zenodo_doi = main["doi"] if zenodo and output_type == "dataset" else None
    return candidate


def group_versions(records):
    """Group DataCite records which are versions of one another."""
    groups = []  # [(doi keys, [attributes])]
    for attributes in records:
        keys = identifiers.doi_keys(attributes["doi"])
        for related in attributes.get("relatedIdentifiers") or []:
            if related.get("relationType") in SAME_OBJECT_RELATIONS and related.get("relatedIdentifierType") == "DOI":
                keys |= identifiers.doi_keys(related.get("relatedIdentifier"))
        members = [attributes]
        for group in [g for g in groups if g[0] & keys]:
            keys |= group[0]
            members = group[1] + members
            groups.remove(group)
        groups.append((keys, members))
    return [members for _, members in groups]


# --- ORCID ----------------------------------------------------------------

def orcid_works(orcid):
    """[{type, title, year, keys}, ...] from an ORCID record's work list."""
    page = _get_json(f"{ORCID_API}/{orcid}/works", headers={"Accept": "application/json"})
    for group in page.get("group") or []:
        summary = group["work-summary"][0]
        keys = set()
        for ident in (group.get("external-ids") or {}).get("external-id") or []:
            if ident.get("external-id-relationship") not in (None, "self"):
                continue
            kind = ident.get("external-id-type")
            value = ident.get("external-id-value")
            if kind == "doi":
                keys |= identifiers.doi_keys(value)
            elif kind == "arxiv":
                keys |= identifiers.arxiv_keys(value)
            elif kind == "bibcode":
                keys.add(f"ads:{value}")
        year = ((summary.get("publication-date") or {}).get("year") or {}).get("value")
        yield {
            "type": summary.get("type"),
            "title": identifiers.clean_text(((summary.get("title") or {}).get("title") or {}).get("value")),
            "year": int(year) if year else None,
            "keys": keys,
        }


def _first(value):
    if isinstance(value, list):
        return value[0] if value else None
    return value


def fetch_csl(doi):
    """Citation metadata for any DOI (Crossref, DataCite, ...)."""
    return _get_json(f"https://doi.org/{quote(doi, safe='/():;')}", headers={"Accept": CSL_JSON})


def csl_date(csl):
    for field in ("published-online", "published-print", "published", "issued"):
        parts = ((csl.get(field) or {}).get("date-parts") or [[None]])[0]
        if parts and parts[0]:
            parts = [int(p) for p in parts] + [1] * (3 - len(parts))
            return "%04d-%02d-%02d" % tuple(parts[:3])
    return None


def csl_candidate(output_type, keys):
    """A candidate from DOI metadata, for things INSPIRE doesn't index."""
    doi = next((k[4:] for k in sorted(keys) if k.startswith("doi:")), None)
    arxiv = next((k[6:] for k in sorted(keys) if k.startswith("arxiv:")), None)
    csl = fetch_csl(doi or f"{identifiers.ARXIV_DOI_PREFIX}{arxiv}")
    names = []
    for author in csl.get("author") or []:
        if author.get("family"):
            names.append(", ".join(filter(None, [author["family"], author.get("given")])))
        elif author.get("literal") or author.get("name"):
            names.append(author.get("literal") or author.get("name"))
    fields = {
        "title": identifiers.clean_text(_first(csl.get("title"))),
        "authors": _truncate_authors(names),
        "collaborations": _collaboration_names(names),
        "created": csl_date(csl),
        "doi": doi,
        "arxiv": arxiv,
        "journal": identifiers.clean_text(_first(csl.get("container-title"))) or None,
    }
    if fields["journal"] and fields["created"]:
        fields["year"] = int(fields["created"][:4])
    fields = {k: v for k, v in fields.items() if v}
    if output_type == "publication":
        return Candidate(output_type, keys, "ORCID", fields=fields)

    record = {
        "type": output_type,
        "title": fields.get("title") or "TODO: title",
        "authors": fields.get("authors") or ["TODO: authors"],
        "created": fields.get("created") or "TODO: YYYY-MM-DD",
        "links": {"doi": doi} if doi else {},
        "sources": ["altmetric"] if doi else [],
    }
    return Candidate(output_type, keys, "ORCID", record=record)


# --- searching ------------------------------------------------------------

def search_inspire(people, registry, report):
    for person, window in people:
        try:
            bais = inspire_bais(person)
            if not bais:
                report.problem(f"{person['id']}: no INSPIRE author record found for their ORCID "
                               "(set links.inspire to their BAI if they have one)")
            for bai in bais:
                print(f"[{person['id']}] searching INSPIRE ({bai})")
                for metadata in inspire_works(bai):
                    if in_window(add_output.inspire_date(metadata), window):
                        registry.add(inspire_candidate(metadata)).people.add(person["id"])
        except requests.RequestException as exc:
            report.problem(f"{person['id']}: INSPIRE search failed: {exc}")


def search_datacite(people, registry, known, report):
    found = {}  # doi -> (attributes, {person ids})
    windows = {}
    for person, window in people:
        if not person.get("orcid"):
            continue
        windows[person["id"]] = window
        print(f"[{person['id']}] searching DataCite")
        try:
            for attributes in datacite_works(person["orcid"]):
                if attributes.get("types", {}).get("resourceTypeGeneral") in DATACITE_TYPES:
                    found.setdefault(attributes["doi"].lower(), (attributes, set()))[1].add(person["id"])
        except requests.RequestException as exc:
            report.problem(f"{person['id']}: DataCite search failed: {exc}")

    for versions in group_versions([attributes for attributes, _ in found.values()]):
        candidate = datacite_candidate(versions)
        authors = set().union(*(found[a["doi"].lower()][1] for a in versions))
        authors = {p for p in authors if in_window(candidate.created, windows[p])}
        if not authors:
            continue
        # only enrich things which are actually new: it costs a request
        if candidate.zenodo_doi and not known.find(candidate.keys, candidate.type, candidate.title) \
                and not registry.find(candidate.keys, candidate.type, candidate.title):
            add_zenodo_details(candidate, report)
        registry.add(candidate).people |= authors


def add_zenodo_details(candidate, report):
    """File format and size, which DataCite doesn't carry."""
    try:
        details = add_output.zenodo_dataset_record(add_output.fetch_zenodo(candidate.zenodo_doi))
    except requests.RequestException as exc:
        report.problem(f"Zenodo lookup for {candidate.zenodo_doi} failed: {exc}")
        return
    dataset = {k: v for k, v in details["dataset"].items() if not v.startswith("TODO")}
    candidate.record["dataset"] = dataset


def search_orcid(people, registry, known, report):
    for person, window in people:
        if not person.get("orcid"):
            continue
        print(f"[{person['id']}] searching ORCID")
        try:
            works = list(orcid_works(person["orcid"]))
        except requests.RequestException as exc:
            report.problem(f"{person['id']}: ORCID search failed: {exc}")
            continue
        for work in works:
            first, last = window
            year = work["year"]
            if year and (year < first.year or (last and year > last.year)):
                continue
            output_type = ORCID_TYPES.get(work["type"])
            if known.find(work["keys"], output_type, work["title"]):
                continue
            existing = registry.find(work["keys"], output_type, work["title"])
            if existing:
                existing.people.add(person["id"])
                registry.index(existing, work["keys"])
                continue
            label = f"{work['title'] or '(untitled)'} ({person['id']}, {work['type']}, {year or 'undated'})"
            if not output_type:
                report.unsupported.append(f"{label}: type isn't tracked")
                continue
            if not any(k.startswith(("doi:", "arxiv:")) for k in work["keys"]):
                report.unsupported.append(f"{label}: no DOI or arXiv id")
                continue
            try:
                metadata = inspire_lookup(work["keys"]) if output_type == "publication" else None
                candidate = inspire_candidate(metadata) if metadata else csl_candidate(output_type, work["keys"])
            except (requests.RequestException, ValueError) as exc:
                report.problem(f"lookup failed for {label}: {exc}")
                continue
            candidate.keys |= work["keys"]
            if in_window(candidate.created, window) or not candidate.created:
                registry.add(candidate).people.add(person["id"])


# --- repository state -----------------------------------------------------

def load_known():
    """A registry of what's already tracked, from data/outputs/."""
    known = Registry()
    for path in sorted(glob.glob(OUTPUTS_GLOB)):
        with open(path, encoding="utf-8") as f:
            doc = yaml.safe_load(f)
        if not doc:
            continue
        candidate = Candidate(doc.get("type"), identifiers.record_keys(doc), "repository", record=doc)
        known.candidates.append(candidate)
        keys = set(candidate.keys)
        title = identifiers.title_key(candidate.type, candidate.title)
        if title:
            keys.add(title)
        known.index(candidate, keys)
    return known


def load_ignored(report, path=IGNORE_PATH):
    if not os.path.exists(path):
        return set()
    with open(path, encoding="utf-8") as f:
        entries = (yaml.safe_load(f) or {}).get("ignored") or []
    ignored = set()
    for entry in entries:
        keys = identifiers.parse_key(entry)
        if not keys:
            report.problem(f"{path}: unrecognised entry {entry!r}")
        ignored |= keys
    return ignored


def unused_id(title, created, taken):
    base = add_output.slugify(title)
    if len(base) > MAX_ID_LENGTH:
        base = base[:MAX_ID_LENGTH].rsplit("-", 1)[0]
    if not base:
        return None
    output_id = base
    if output_id in taken and created:
        output_id = f"{base}-{created[:4]}"
    number = 2
    while output_id in taken:
        output_id = f"{base}-{number}"
        number += 1
    return output_id


def build_record(candidate, output_id):
    group_authors = [{"id": p} for p in sorted(candidate.people)]
    if candidate.record is None:
        return add_output.publication_record(candidate.fields, output_id, group_authors)
    return {**candidate.record, "id": output_id, "group_authors": group_authors}


def preferred_key(keys):
    """The most durable identifier, for the ignore file."""
    for kind in ("inspire", "arxiv", "doi", "repo", "ads"):
        for key in sorted(keys):
            if key.startswith(f"{kind}:"):
                return key
    return None


# --- summary ----------------------------------------------------------------

def _section(title, lines, note=None):
    if not lines:
        return []
    return [f"## {title} ({len(lines)})", ""] + ([note, ""] if note else []) + [f"- {x}" for x in lines] + [""]


def summarise(added, duplicates, incomplete, untagged, report):
    def describe(item):
        candidate, record = item
        key = preferred_key(candidate.keys)
        people = ", ".join(sorted(candidate.people))
        return f"{record['title']} &mdash; {record['type']}, {record['created']}; {people}; `{key}`"

    lines = []
    lines += _section("New outputs", [describe(i) for i in added if not i[1].get("collaborations")])
    lines += _section("New collaboration outputs", [describe(i) for i in added if i[1].get("collaborations")])
    if lines:
        lines = [f"To reject an output, delete its file **and** add the identifier shown to "
                 f"`{IGNORE_PATH}`, otherwise it will be proposed again.", ""] + lines
    lines += _section("Not added: incomplete", incomplete, "Add these by hand with `scripts/add_output.py`.")
    lines += _section("Not added: same title as a tracked output", duplicates,
                      "Probably another version of the same thing.")
    lines += _section("Tracked outputs with group members not tagged", untagged,
                      "Add these to `group_authors` if they're right.")
    lines += _section("Not added: other ORCID entries", report.unsupported)
    lines += _section("Problems during this search", report.problems)
    return "\n".join(lines) if lines else "No new outputs found.\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="report what would be added without writing files")
    parser.add_argument("--person", action="append", help="only search for this person id (repeatable)")
    parser.add_argument("--since", type=datetime.date.fromisoformat, help="ignore outputs before this date")
    parser.add_argument("--grace-days", type=int, default=365,
                        help="count outputs dated up to this long after someone left (default: %(default)s)")
    parser.add_argument("--summary", help="also write the Markdown summary to this file")
    args = parser.parse_args()

    report = Report()
    roster = people_match.load_people()
    if args.person:
        unknown = set(args.person) - {p["id"] for p in roster}
        if unknown:
            parser.error(f"no such person: {', '.join(sorted(unknown))}")
        roster = [p for p in roster if p["id"] in args.person]

    people = []
    for person in sorted(roster, key=lambda p: p["id"]):
        if not (person.get("orcid") or (person.get("links") or {}).get("inspire")):
            continue
        window = membership_window(person, args.grace_days, args.since)
        if window is None:
            report.problem(f"{person['id']}: skipped, `joined` is not a valid date")
            continue
        people.append((person, window))
    if not people:
        report.problem("nobody to search for: add `orcid` to files in data/people/")

    known = load_known()
    ignored = load_ignored(report)
    registry = Registry()
    search_inspire(people, registry, report)
    search_datacite(people, registry, known, report)
    search_orcid(people, registry, known, report)

    added, duplicates, incomplete, untagged = [], [], [], []
    taken = {os.path.splitext(os.path.basename(p))[0] for p in glob.glob(OUTPUTS_GLOB)}
    for candidate in sorted(registry.candidates, key=lambda c: (c.created or "", c.title)):
        if candidate.keys & ignored:
            continue
        match = known.find(candidate.keys)
        if match:
            tagged = {e["id"] for e in match.record.get("group_authors") or []}
            missing = sorted(candidate.people - tagged)
            if missing:
                untagged.append(f"`{match.record['id']}`: {', '.join(missing)}")
            continue
        match = known.find(set(), candidate.type, candidate.title)
        if match:
            duplicates.append(f"{candidate.title} (`{preferred_key(candidate.keys)}`) "
                              f"matches `{match.record['id']}`")
            continue
        output_id = unused_id(candidate.title, candidate.created, taken)
        record = build_record(candidate, output_id or "untitled")
        problems = [f"{'.'.join(map(str, e.path)) or '(root)'}: {e.message}"
                    for e in add_output.validate_record(record)]
        problems += [f"{where} is missing" for where, _ in add_output.find_todos(record)]
        if not _as_date(record.get("created")) and not add_output.find_todos(record.get("created")):
            problems.append(f"created: {record.get('created')!r} is not a date")
        if not output_id:
            problems.append("no usable title")
        if problems:
            incomplete.append(f"{candidate.title or '(untitled)'} (`{preferred_key(candidate.keys)}`): "
                              + "; ".join(problems))
            continue
        taken.add(output_id)
        added.append((candidate, record))
        if not args.dry_run:
            with open(os.path.join("data/outputs", f"{output_id}.yaml"), "w", encoding="utf-8") as f:
                f.write(add_output.ordered_dump(record))

    summary = summarise(added, duplicates, incomplete, untagged, report)
    if args.summary:
        with open(args.summary, "w", encoding="utf-8") as f:
            f.write(summary)
    print()
    print(summary)
    collaboration = sum(bool(r.get("collaborations")) for _, r in added)
    verb = "Would add" if args.dry_run else "Added"
    print(f"{verb} {len(added)} output(s), {collaboration} of them from collaborations.")


if __name__ == "__main__":
    main()
