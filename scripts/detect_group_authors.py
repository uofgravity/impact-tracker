#!/usr/bin/env python3
"""Find group members among the authors of outputs in data/outputs/*.yaml.

Authors are taken from the *full* author list of each output's INSPIRE-HEP or
NASA ADS record (which keep per-author identifiers even for a collaboration
paper whose `authors` field we've collapsed to the collaboration name), from
DataCite or Crossref for outputs known only by DOI, and from the GitHub logins
listed as authors of software.

Matches are only counted for outputs dated while the person was in the group
(with no `joined` date, they are assumed to have been there all along). They are either confirmed (ORCID, INSPIRE BAI or profile, GitHub login) or
unconfirmed (name only). With --write, confirmed matches are added to
group_authors; unconfirmed ones are always left for a human to check.
Existing group_authors entries are never changed or removed.

Examples:
  python scripts/detect_group_authors.py
  python scripts/detect_group_authors.py --write
  python scripts/detect_group_authors.py --only gw150914-discovery
"""
import argparse
import glob
import os
import sys
from urllib.parse import quote

import requests
import yaml

import add_output
import discover_outputs
import identifiers
import people_match
import webapi
import yaml_edit

OUTPUTS_GLOB = "data/outputs/*.yaml"


def doi_identities(doi):
    response = webapi.get(f"{discover_outputs.DATACITE_API}/{quote(doi, safe='/():;')}", timeout=30)
    if response.status_code != 404:
        response.raise_for_status()
        return people_match.datacite_identities(response.json()["data"]["attributes"])
    # not a DataCite DOI, so most likely Crossref
    return people_match.csl_identities(discover_outputs.fetch_csl(doi))


def output_identities(record):
    """Every author identity we can find for an output."""
    links = record.get("links") or {}
    keys = identifiers.record_keys(record)
    found = []

    if record.get("type") == "publication":
        inspire = {k for k in keys if k.startswith("inspire:")}
        if inspire:
            metadata = add_output.fetch_inspire(recid=links["inspire"])
            if not metadata:
                raise requests.RequestException(f"no INSPIRE record {links['inspire']}")
        else:
            lookup = {k for k in keys if k.startswith(("doi:", "arxiv:"))}
            hit = discover_outputs.inspire_lookup(lookup)
            # the search result only has names; the full record has the ids
            metadata = add_output.fetch_inspire(recid=hit["control_number"]) if hit else None
        if metadata:
            found += people_match.inspire_identities(metadata)
        if links.get("ads"):
            ads_doc = add_output.fetch_ads(links["ads"])
            if ads_doc:
                found += people_match.ads_identities(ads_doc)

    doi = identifiers.norm_doi(links.get("doi") or links.get("zenodo"))
    if not found and doi:
        found += doi_identities(doi)

    authors = [str(a) for a in record.get("authors") or []]
    if record.get("type") == "software":
        # software authors are often GitHub logins, taken from the contributors
        found += [people_match.identity(github=a) for a in authors if people_match.github_login(a)]
    if not any(a["full_name"] for a in found):
        found += [people_match.identity(a) for a in authors]
    return found


def split_by_membership(record, people, grace_days):
    """(people who were in the group at the time, those who weren't)."""
    created = add_output._normalize_date(str(record.get("created") or ""))
    inside, outside = [], []
    for person in people:
        window = discover_outputs.membership_window(person, grace_days)
        # don't rule anyone out just because the output's date is unknown
        counts = window and (not discover_outputs._as_date(created) or discover_outputs.in_window(created, window))
        (inside if counts else outside).append(person)
    return inside, outside


def tag(path, person_ids):
    document, editor = yaml_edit.load(path)
    yaml_edit.extend_list(document, "group_authors", [yaml_edit.block_map({"id": p}) for p in person_ids])
    yaml_edit.save(path, document, editor)


def identifier_suggestions(unconfirmed, people):
    """ORCIDs which, once added to a people file, would confirm name matches."""
    without = {p["id"] for p in people if not p.get("orcid")}
    suggestions = {}
    for output_id, match in unconfirmed:
        if match.person_id in without and match.orcid:
            entry = suggestions.setdefault((match.person_id, match.orcid), [match, 0])
            entry[1] += 1
    return [
        f"`{person_id}`: `{orcid}` belongs to {match.name!r}"
        f"{f' ({match.affiliation})' if match.affiliation else ''}, an author of {count} output(s)"
        for (person_id, orcid), (match, count) in sorted(suggestions.items())
    ]


def profile_suggestions(unconfirmed, people):
    """INSPIRE profiles without an ORCID which look like a second profile of
    someone we know by ORCID."""
    with_orcid = {p["id"] for p in people if p.get("orcid")}
    found = {}
    for _, match in unconfirmed:
        if match.person_id in with_orcid and match.bai and not match.orcid:
            entry = found.setdefault((match.person_id, match.bai), [match, 0])
            entry[1] += 1
    return [
        f"`{person_id}`: `{bai}` is {match.name!r}"
        f"{f' ({match.affiliation})' if match.affiliation else ''}, an author of {count} output(s)"
        for (person_id, bai), (match, count) in sorted(found.items())
    ]


def _section(title, lines, note=None):
    if not lines:
        return []
    return [f"## {title} ({len(lines)})", ""] + ([note, ""] if note else []) + [f"- {x}" for x in lines] + [""]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", help="only check this output's id, instead of every output")
    parser.add_argument("--write", action="store_true", help="add confirmed matches to group_authors")
    parser.add_argument("--grace-days", type=int, default=365,
                        help="count outputs dated up to this long after someone left (default: %(default)s)")
    parser.add_argument("--summary", help="also write the Markdown summary to this file")
    args = parser.parse_args()

    people = people_match.load_people()
    if not people:
        print("data/people/*.yaml is empty - nothing to match against.", file=sys.stderr)
        return

    paths = sorted(glob.glob(OUTPUTS_GLOB))
    if args.only:
        paths = [p for p in paths if os.path.splitext(os.path.basename(p))[0] == args.only]
        if not paths:
            print(f"error: no output with id {args.only!r}", file=sys.stderr)
            sys.exit(1)

    confirmed, unconfirmed, outside_dates, problems = [], [], [], []
    for path in paths:
        output_id = os.path.splitext(os.path.basename(path))[0]
        with open(path, encoding="utf-8") as f:
            record = yaml.safe_load(f)
        if not record:
            continue
        already = {e["id"] for e in record.get("group_authors") or [] if isinstance(e, dict)}
        untagged = [p for p in people if p["id"] not in already]
        if not untagged:
            continue
        print(f"checking {output_id}", file=sys.stderr)
        try:
            found = output_identities(record)
        except (requests.RequestException, KeyError, ValueError) as exc:
            problems.append(f"`{output_id}`: {exc}")
            continue

        inside, outside = split_by_membership(record, untagged, args.grace_days)
        matches = people_match.match_people(found, inside)
        sure = [m for m in matches if m.confirmed]
        if sure:
            confirmed.append(f"`{output_id}`: " + ", ".join(f"{m.person_id} ({m.confidence})" for m in sure))
            if args.write:
                tag(path, [m.person_id for m in sure])
        unconfirmed += [(output_id, m) for m in matches if not m.confirmed]
        # only worth mentioning if it would otherwise have been tagged
        early_or_late = [m.person_id for m in people_match.match_people(found, outside) if m.confirmed]
        if early_or_late:
            outside_dates.append(f"`{output_id}` ({record.get('created')}): {', '.join(early_or_late)}")

    lines = []
    lines += _section("Group authors added" if args.write else "Confirmed group authors (add with --write)",
                      confirmed)
    lines += _section("Possible group authors, by name only",
                      [f"`{output_id}`: {m.person_id} matches {m.name!r}" for output_id, m in unconfirmed],
                      "Check these and add them to `group_authors` by hand.")
    lines += _section("ORCIDs which would confirm name matches", identifier_suggestions(unconfirmed, people),
                      "If one is the right person, add it as `orcid` in their `data/people/` file.")
    lines += _section("INSPIRE profiles which would confirm name matches",
                      profile_suggestions(unconfirmed, people),
                      "If this is an older profile of the same person, add the id under `links.inspire` "
                      "(a list is allowed) in their `data/people/` file.")
    lines += _section("Authors, but outside their membership dates", outside_dates,
                      "Not added. Check `joined` and `left` if any of these should count.")
    lines += _section("Outputs which couldn't be checked", problems)
    summary = "\n".join(lines) if lines else "No new group authors found.\n"
    if args.summary:
        with open(args.summary, "w", encoding="utf-8") as f:
            f.write(summary)
    print(summary)


if __name__ == "__main__":
    main()
