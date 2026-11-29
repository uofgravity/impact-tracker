#!/usr/bin/env python3
"""Fill in journal details for preprints which have since been published.

Every publication in data/outputs/ without both a journal and a journal DOI
is looked up on INSPIRE-HEP (falling back to arXiv for papers INSPIRE doesn't
index, and using NASA ADS for the bibcode if ADS_TOKEN is set). Missing
details are added, and arXiv DOIs/bibcodes are replaced by the published
ones. Nothing else that is already filled in gets changed, and the id,
filename and creation date stay the same so metric history carries over.

Examples:
  python scripts/update_publications.py --dry-run
  python scripts/update_publications.py --only my-paper-id
  python scripts/update_publications.py --all   # also re-check complete records
"""
import argparse
import glob
import os
import sys
import xml.etree.ElementTree as ElementTree

import requests
from ruamel.yaml import YAML

import add_output
import discover_outputs
import identifiers
import webapi
import yaml_edit

OUTPUTS_GLOB = "data/outputs/*.yaml"


def is_preprint_doi(doi):
    return identifiers.norm_doi(doi).startswith(identifiers.ARXIV_DOI_PREFIX)


def is_preprint_bibcode(bibcode):
    return "arxiv" in str(bibcode).lower()


def is_preprint_journal(journal):
    return str(journal).lower().startswith("arxiv")


def needs_update(record):
    if record.get("type") != "publication":
        return False
    journal = (record.get("publication") or {}).get("journal")
    doi = (record.get("links") or {}).get("doi")
    return not journal or is_preprint_journal(journal) or not doi or is_preprint_doi(doi)


def from_arxiv(arxiv):
    """DOI and journal for a paper whose authors told arXiv where it appeared."""
    response = webapi.get("https://export.arxiv.org/api/query", params={"id_list": arxiv}, timeout=60)
    response.raise_for_status()
    doi = ElementTree.fromstring(response.content).findtext(
        "{http://www.w3.org/2005/Atom}entry/{http://arxiv.org/schemas/atom}doi"
    )
    if not doi:
        return {}
    csl = discover_outputs.fetch_csl(doi.strip())
    found = {"doi": doi.strip()}
    journal = identifiers.clean_text(discover_outputs._first(csl.get("container-title")))
    if journal:
        found["journal"] = journal
        date = discover_outputs.csl_date(csl)
        if date:
            found["year"] = int(date[:4])
    return found


def ads_bibcode(arxiv):
    token = os.environ.get("ADS_TOKEN")
    if not token:
        return None
    response = webapi.get(
        "https://api.adsabs.harvard.edu/v1/search/query",
        params={"q": f"identifier:arXiv:{arxiv}", "fl": "bibcode"},
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
    )
    response.raise_for_status()
    docs = response.json().get("response", {}).get("docs", [])
    return docs[0].get("bibcode") if docs else None


def look_up(record):
    """Whatever the services now know about this paper (parse_inspire fields)."""
    keys = identifiers.record_keys(record)
    arxiv = next((k[6:] for k in sorted(keys) if k.startswith("arxiv:")), None)
    inspire_keys = {k for k in keys if k.startswith("inspire:")}
    metadata = discover_outputs.inspire_lookup(inspire_keys or keys)
    if metadata:
        found = add_output.parse_inspire(metadata)
        arxiv = arxiv or found.get("arxiv")
    else:
        found = from_arxiv(arxiv) if arxiv else {}
    if arxiv and (found.get("journal") or found.get("doi")):
        bibcode = ads_bibcode(arxiv)
        if bibcode and not is_preprint_bibcode(bibcode):
            found["ads"] = bibcode
    return found


def changes_for(record, found):
    """[(section or None, field, new value), ...]"""
    links = record.get("links") or {}
    publication = record.get("publication") or {}
    changes = []
    sources = []

    journal = found.get("journal")
    old_journal = publication.get("journal")
    if journal and not is_preprint_journal(journal) and (not old_journal or is_preprint_journal(old_journal)):
        changes.append(("publication", "journal", journal))
        if found.get("year") and found["year"] != publication.get("year"):
            changes.append(("publication", "year", found["year"]))
    if found.get("arxiv") and not publication.get("arxiv"):
        changes.append(("publication", "arxiv", found["arxiv"]))

    doi = found.get("doi")
    if doi and not is_preprint_doi(doi) and (not links.get("doi") or is_preprint_doi(links["doi"])):
        changes.append(("links", "doi", doi))
        sources.append("altmetric")

    bibcode = found.get("ads")
    old_bibcode = links.get("ads")
    if bibcode and bibcode != old_bibcode and (
        not old_bibcode or (is_preprint_bibcode(old_bibcode) and not is_preprint_bibcode(bibcode))
    ):
        changes.append(("links", "ads", bibcode))
        sources.append("ads_citations")

    if found.get("inspire") and not links.get("inspire"):
        changes.append(("links", "inspire", found["inspire"]))
        sources.append("inspire_citations")

    if found.get("collaborations") and not record.get("collaborations"):
        changes.append((None, "collaborations", found["collaborations"]))

    new_sources = [s for s in sources if s not in (record.get("sources") or [])]
    if new_sources:
        changes.append((None, "sources", list(record.get("sources") or []) + new_sources))
    return changes


def apply_changes(document, changes):
    for section, field, value in changes:
        if section:
            if not document.get(section):
                yaml_edit.insert_ordered(document, section, yaml_edit.block_map())
            document[section].fa.set_block_style()
            document[section][field] = value
        else:
            present = document.get(field) or []
            yaml_edit.extend_list(document, field, [v for v in value if v not in present])


def update_file(path, dry_run=False):
    """Returns a list of human-readable changes (empty if nothing to do)."""
    document, editor = yaml_edit.load(path)

    changes = changes_for(document, look_up(document))
    if changes and not dry_run:
        apply_changes(document, changes)
        yaml_edit.save(path, document, editor)
    return [f"{section + '.' if section else ''}{field} = {value!r}" for section, field, value in changes]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="report changes without writing them")
    parser.add_argument("--only", help="only check this output id")
    parser.add_argument("--all", action="store_true", help="also check publications which look complete")
    parser.add_argument("--summary", help="also write a Markdown summary to this file")
    args = parser.parse_args()

    paths = sorted(glob.glob(OUTPUTS_GLOB))
    if args.only:
        paths = [p for p in paths if os.path.splitext(os.path.basename(p))[0] == args.only]
        if not paths:
            parser.error(f"no output with id {args.only!r}")

    reader = YAML(typ="safe")
    updated, problems = [], []
    for path in paths:
        output_id = os.path.splitext(os.path.basename(path))[0]
        with open(path, encoding="utf-8") as f:
            record = reader.load(f)
        if not record or record.get("type") != "publication":
            continue
        if not (args.all or needs_update(record)) or not identifiers.record_keys(record):
            continue
        try:
            changes = update_file(path, args.dry_run)
        except (requests.RequestException, ElementTree.ParseError, ValueError) as exc:
            print(f"warning: {output_id}: {exc}", file=sys.stderr)
            problems.append(f"- `{output_id}`: {exc}")
            continue
        if changes:
            updated.append(f"- `{output_id}`: " + "; ".join(changes))

    lines = []
    if updated:
        lines += [f"## Updated publications ({len(updated)})", ""] + updated + [""]
    if problems:
        lines += [f"## Publications which couldn't be checked ({len(problems)})", ""] + problems + [""]
    summary = "\n".join(lines) if lines else "No publication details to update.\n"
    if args.summary:
        with open(args.summary, "w", encoding="utf-8") as f:
            f.write(summary)
    print(summary)


if __name__ == "__main__":
    main()
