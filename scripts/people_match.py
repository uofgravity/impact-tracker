"""Shared helpers for matching data/people/*.yaml against the authors of an
output.

An "identity" is one author as some service describes them: a name, plus
whatever identifies them (ORCID, INSPIRE BAI, GitHub login, or a link to
their INSPIRE-HEP author profile).

A match on an identifier is confirmed. A name alone is not - "Smith, J."
collides across authors - but most INSPIRE author entries link to a profile
which carries identifiers, so a name match is checked against that profile:
it is then either confirmed, ruled out (the profile belongs to someone with a
different ORCID), or stays unconfirmed. Only confirmed matches may be written
to an output automatically.
"""
import glob
import re
import sys
import unicodedata
from typing import NamedTuple, Optional

import requests
import yaml

import webapi

PEOPLE_GLOB = "data/people/*.yaml"
UNCONFIRMED = "name (unconfirmed)"


class Match(NamedTuple):
    person_id: str
    confidence: str
    name: str
    orcid: Optional[str] = None    # the matched author's, if known
    affiliation: Optional[str] = None
    bai: Optional[str] = None      # the matched author's, if known

    @property
    def confirmed(self):
        return self.confidence != UNCONFIRMED


def identity(full_name="", orcid=None, bai=None, github=None, profile=None, affiliation=None):
    return {
        "full_name": full_name, "orcid": orcid, "bai": bai, "github": github,
        "profile": profile, "affiliation": affiliation,
    }


def load_people():
    people = []
    for path in sorted(glob.glob(PEOPLE_GLOB)):
        with open(path, encoding="utf-8") as f:
            doc = yaml.safe_load(f) or {}
        if doc.get("id"):
            # a stray space here would otherwise end up in group_authors
            doc["id"] = str(doc["id"]).strip()
            people.append(doc)
    return people


# --- normalising ------------------------------------------------------------

def norm_orcid(value):
    match = re.search(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", str(value or "").upper())
    return match.group(0) if match else None


def github_login(value):
    """The login from either 'jsmith' or 'https://github.com/jsmith'."""
    value = str(value or "").strip().rstrip("/")
    value = re.sub(r"^(https?://)?(www\.)?github\.com/", "", value, flags=re.IGNORECASE)
    return value.lower() if re.fullmatch(r"[A-Za-z0-9-]+", value) else None


def _plain(text):
    text = unicodedata.normalize("NFKD", text).lower()
    return "".join(c for c in text if not unicodedata.combining(c))


def name_key(name):
    """('smith', 'jane') from either 'Smith, Jane A.' (INSPIRE/ADS style) or
    'Jane Smith' (our data/people/*.yaml style). The second part is just 'j'
    if only an initial is given."""
    name = (name or "").strip()
    if not name:
        return None
    if "," in name:
        last, rest = name.split(",", 1)
    else:
        parts = name.split()
        if len(parts) < 2:
            return (_plain(parts[0]), "")
        last, rest = parts[-1], " ".join(parts[:-1])
    given = re.split(r"[\s.\-]+", _plain(rest).strip())
    return (_plain(last).strip(), given[0] if given else "")


def names_compatible(a, b):
    """Could these two names be the same person? Surnames and first initials
    must agree. Deliberately loose about the rest ('Ollie' may publish as
    'Oliver'): identifiers, or a human, settle it."""
    a, b = name_key(a), name_key(b)
    if not a or not b or not a[1] or not b[1]:
        return False
    (last_a, given_a), (last_b, given_b) = a, b
    # 'van der Smith, J.' against 'Jane van der Smith'
    if not (last_a == last_b or last_a.endswith(f" {last_b}") or last_b.endswith(f" {last_a}")):
        return False
    return given_a[0] == given_b[0]


def person_bais(person):
    """`links.inspire` may be one BAI or a list of them."""
    value = (person.get("links") or {}).get("inspire") or []
    return [value] if isinstance(value, str) else list(value)


# --- identities from each service -------------------------------------------

def inspire_identities(metadata):
    """From a *full* (uncollapsed) INSPIRE authors list - the same record
    scripts/add_output.py collapses to a single collaboration-name entry when
    the author list is very large."""
    identities = []
    for author in metadata.get("authors") or []:
        ids = {(i.get("schema") or "").upper(): i.get("value") for i in author.get("ids") or []}
        affiliations = author.get("affiliations") or [{}]
        identities.append(identity(
            author.get("full_name", ""),
            orcid=ids.get("ORCID"),
            bai=ids.get("INSPIRE BAI"),
            profile=(author.get("record") or {}).get("$ref"),
            affiliation=affiliations[0].get("value"),
        ))
    return identities


def ads_identities(doc):
    """From an ADS search doc fetched with `orcid_pub` in its `fl` param (see
    add_output.fetch_ads) - `orcid_pub` is positionally aligned with `author`,
    with '-' for an unknown ORCID."""
    authors = doc.get("author") or []
    orcids = doc.get("orcid_pub") or []
    return [
        identity(name, orcid=orcids[i] if i < len(orcids) and orcids[i] not in ("-", "", None) else None)
        for i, name in enumerate(authors)
    ]


def datacite_identities(attributes):
    identities = []
    for creator in attributes.get("creators") or []:
        orcid = next(
            (norm_orcid(i.get("nameIdentifier")) for i in creator.get("nameIdentifiers") or []
             if str(i.get("nameIdentifierScheme", "")).upper() == "ORCID"),
            None,
        )
        identities.append(identity(creator.get("name", ""), orcid=orcid))
    return identities


def csl_identities(csl):
    return [
        identity(
            ", ".join(filter(None, [a.get("family"), a.get("given")])) or a.get("literal") or a.get("name") or "",
            orcid=norm_orcid(a.get("ORCID")),
        )
        for a in csl.get("author") or []
    ]


_profiles = {}


def fetch_profile(url):
    """{orcid, bai} from an INSPIRE author profile ($ref of an author entry)."""
    if url not in _profiles:
        try:
            response = webapi.get(url, timeout=30)
            response.raise_for_status()
            ids = {i.get("schema"): i.get("value") for i in response.json()["metadata"].get("ids") or []}
            _profiles[url] = {"orcid": ids.get("ORCID"), "bai": ids.get("INSPIRE BAI")}
        except (requests.RequestException, KeyError, ValueError) as exc:
            print(f"warning: could not read author profile {url}: {exc}", file=sys.stderr)
            return {}
    return _profiles[url]


# --- matching ---------------------------------------------------------------

def match_person(person, identities, lookup_profile=fetch_profile):
    """The best Match for this person among these identities, or None."""
    wanted = {
        "orcid": norm_orcid(person.get("orcid")),
        "bai": set(person_bais(person)),
        "github": github_login((person.get("links") or {}).get("github")),
    }
    labels = {"orcid": "orcid", "bai": "inspire-bai", "github": "github"}

    def compare(found, kind):
        """True/False if both sides have this identifier, else None."""
        theirs = found.get(kind)
        if kind == "orcid":
            theirs = norm_orcid(theirs)
        elif kind == "github":
            theirs = github_login(theirs)
        if not (wanted[kind] and theirs):
            return None
        return theirs in wanted[kind] if kind == "bai" else theirs == wanted[kind]

    # identifiers on the author entry itself
    for kind in ("orcid", "bai", "github"):
        for author in identities:
            if compare(author, kind):
                return Match(person["id"], labels[kind], author["full_name"] or author["github"])

    unconfirmed = None
    for author in identities:
        if not names_compatible(person.get("name", ""), author["full_name"]):
            continue
        # only a different ORCID rules someone out: one person can easily have
        # several INSPIRE profiles, and so several BAIs
        if compare(author, "orcid") is False:
            continue
        profile = lookup_profile(author["profile"]) if author.get("profile") else {}
        results = {kind: compare(profile, kind) for kind in ("orcid", "bai")}
        if any(results.values()):
            return Match(person["id"], "inspire-profile", author["full_name"])
        if results["orcid"] is False:
            continue    # the profile belongs to somebody else
        unconfirmed = unconfirmed or Match(
            person["id"], UNCONFIRMED, author["full_name"],
            norm_orcid(author.get("orcid") or profile.get("orcid")), author.get("affiliation"),
            author.get("bai") or profile.get("bai"),
        )
    return unconfirmed


def match_people(identities, people, exclude_ids=(), lookup_profile=fetch_profile):
    matches = (
        match_person(person, identities, lookup_profile)
        for person in people if person["id"] not in exclude_ids
    )
    return [m for m in matches if m]


def print_matches(matches):
    if not matches:
        print("No group-author matches found against data/people/*.yaml.")
        return
    print("Possible group authors (not added automatically - confirm, then add to")
    print("group_authors by hand with any CRediT roles/detail):")
    for match in matches:
        print(f"  - id: {match.person_id}   # {match.confidence} match on {match.name!r}")
