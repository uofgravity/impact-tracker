# Contributing a research output

Add a new software project, publication, or dataset by opening a pull
request that adds one YAML file. No code changes needed.

Much of this happens automatically for anyone in `data/people/` with an
ORCID &mdash; see [Automatic discovery](#automatic-discovery) first.

## Automatic discovery

`.github/workflows/discover.yml` runs every Wednesday (or on demand from
the Actions tab). It updates published details, searches for new outputs,
and opens a pull request with the results. Nothing reaches the dashboard
until that pull request is merged.

### What is searched

Everyone with an `orcid` (or a `links.inspire` BAI) in `data/people/` is
looked up in:

| Source | Finds |
|---|---|
| INSPIRE-HEP | Papers, including collaboration papers |
| DataCite | Datasets and software with a DOI, including Zenodo |
| ORCID | Anything else with a DOI or arXiv id on their ORCID record |

Only outputs dated between a person's `joined` date and a year after their
`left` date count. Without a `joined` date there is no earliest date, so
**everything they have published** up to then is collected. Software which
only exists as a GitHub repository, with no DOI, needs adding by hand.

Outputs already tracked are recognised by DOI, arXiv id, INSPIRE id, ADS
bibcode, repository URL, or an identical title for the same type of output.
New files get `group_authors` filled in (without CRediT roles), and
collaboration outputs get a `collaborations` list.

### Reviewing the pull request

- Edit or delete files on the `bot/discover-outputs` branch as needed.
- To reject an output permanently, delete its file **and** add its
  identifier (shown in the pull request description) to
  `data/discovery/ignored.yaml`. Otherwise it will be proposed again.
- No new search runs while the pull request is open, so that your edits
  are never overwritten.
- The description also lists things that were found but not added, and
  possible group authors to check (see
  [Auto-detecting group authors](#auto-detecting-group-authors)).

### Running it locally

```bash
python scripts/discover_outputs.py --dry-run
python scripts/discover_outputs.py --person jane-smith --since 2025-01-01
```

The first search can find hundreds of outputs, mostly collaboration papers.
Use `--since` (also an input when running the workflow by hand) to start
smaller. Scheduled runs search each person's whole time in the group.

## Published versions of preprints

`scripts/update_publications.py` checks every publication which lacks a
journal or journal DOI, and adds whatever is now available: journal, year,
DOI, ADS bibcode (needs `ADS_TOKEN`), INSPIRE id, and the matching
`sources`. arXiv DOIs and bibcodes are replaced by the published ones;
other values you've entered, and the `id`, are left alone.

```bash
python scripts/update_publications.py --dry-run
python scripts/update_publications.py --all   # also re-check complete records
```

## The fast way: let the tool fill it in

Instead of writing the YAML by hand, give `scripts/add_output.py` an
identifier and it does the lookup for you:

```bash
pip install -r requirements.txt

python scripts/add_output.py publication --doi 10.1103/PhysRevLett.116.061102
python scripts/add_output.py publication --inspire 1421100
python scripts/add_output.py publication --ads 2016PhRvL.116f1102A

python scripts/add_output.py software --repo https://github.com/bilby-dev/bilby

python scripts/add_output.py dataset --zenodo 10.5281/zenodo.7654321
```

It pulls title/authors/date/journal/etc. from INSPIRE-HEP, NASA ADS,
Zenodo, or GitHub as appropriate, derives the `id`/filename from the title
(override with `--id`), auto-fills `sources` based on which links it has,
and runs the same schema check CI does before writing anything. If a
lookup fails or comes back incomplete, it still writes the file but exits
with a non-zero status and prints exactly which fields need to be filled
in by hand (search the file for `TODO`) — it's a starting point, not a
guarantee, so read the result before opening a pull request. Won't
overwrite an existing file unless you pass `--force`.

For a publication with a very large author list (e.g. a LIGO/Virgo/KAGRA
collaboration paper), it uses the collaboration name as the single author
entry when INSPIRE reports one, rather than dumping hundreds of names into
the YAML.

## Writing the file by hand

Create `data/outputs/<your-slug>.yaml`, where `<your-slug>` is a short,
url-safe id (lowercase letters, digits, hyphens) that also becomes the
file's `id` field and the site's `/outputs/<your-slug>/` URL.

**The filename must end in `.yaml`.** A file with no extension, or the
wrong one, is silently invisible to both the site build and the local
validator (though `validate_outputs.py` will now flag a stray file in
`data/outputs/` that doesn't match `*.yaml`, so a pull request will catch
it even if you don't run it locally first).

Pick the template closest to what you're adding:

**Software**
```yaml
id: your-slug
type: software
title: "Your Software Name"
description: "One or two sentences about what it does."
authors:
  - "Last, F."
created: "2023-01-15"        # date of first commit/release - always quoted
tags: [gravitational-waves, bayesian]
links:
  repo: https://github.com/org/repo
  doi: 10.5281/zenodo.XXXXXXX   # optional, if it has a Zenodo concept DOI
  pypi: your-package-name        # optional
sources:
  - github_stats
  - github_releases
  - zenodo          # only if links.doi is a Zenodo DOI
  - pypi_downloads  # only if links.pypi is set
software:
  language: Python
  license: MIT
```

**Publication**
```yaml
id: your-slug
type: publication
title: "Your Paper Title"
authors:
  - "Last, F."
created: "2023-01-15"     # submission or first-posted date
# collaborations: [LIGO Scientific, Virgo]   # only for collaboration papers
links:
  doi: 10.1000/your.doi
  ads: 2023ApJ...000....1A     # ADS bibcode, if you have one
  inspire: "1234567"           # INSPIRE-HEP literature record id, if in HEP
sources:
  - ads_citations       # needs links.ads
  - inspire_citations   # needs links.inspire
  - altmetric           # needs links.doi
publication:
  journal: "Journal Name"
  arxiv: "2301.00000"
  year: 2023
```

**Dataset**
```yaml
id: your-slug
type: dataset
title: "Your Dataset Name"
authors:
  - "Last, F."
created: "2023-01-15"
links:
  doi: 10.5281/zenodo.XXXXXXX
sources:
  - zenodo
  - altmetric
dataset:
  format: HDF5
  size: "1.2 GB"
  repository: Zenodo
```

Only list a `sources` entry if the corresponding `links.*` field is set
&mdash; the fetcher will otherwise have nothing to look up. See the full
field reference in `data/schema/output.schema.json`.

**Important:** dates must be quoted strings (`"2023-01-15"`), not bare
YAML dates, or the schema check will fail.

## Validate locally (optional but recommended)

```bash
pip install -r requirements.txt
python scripts/validate_outputs.py
```

## Open a pull request

A GitHub Action schema-validates your file automatically and will comment
with specific errors if something's missing or malformed. Once merged, the
next scheduled run (weekly) will fetch its first metrics and it will show
up on the dashboard.

## Removing or renaming an output

Delete `data/outputs/<slug>.yaml`. Its history (`data/history/<slug>.jsonl`)
and events (`data/events/<slug>.jsonl`) are left in place unless you delete
them too &mdash; the site simply stops listing an output once its YAML file
is gone.

# Contributing a group member

We're members of large collaborations (LVK etc.) whose papers list the
collaboration as a single author, not individual names. `data/people/`
keeps a roster of current and former group members &mdash; with ORCIDs
&mdash; so we can still say who in the group actually authored a given
collaboration paper, via each output's `group_authors` field.

Create `data/people/<slug>.yaml`, where `<slug>` is a short, url-safe id
(lowercase letters, digits, hyphens) that also becomes the file's `id`
field and is what `group_authors` entries in `data/outputs/*.yaml`
reference.

```yaml
id: your-slug
name: "Jane Smith"
orcid: "0000-0002-1825-0097"   # optional
role: "PhD student"             # optional, free text
status: current                 # current | former
joined: "2021-09-01"            # always quoted
# left: "2025-06-30"            # required (and only set) when status: former
links:
  website: https://example.org/~jsmith   # optional
  github: https://github.com/jsmith      # optional
  inspire: J.Smith.1                     # optional, INSPIRE-HEP author id/BAI (or a list)
```

`status: former` requires a `left` date; `status: current` must not have
one. See the full field reference in `data/schema/person.schema.json`.

## Naming group members as authors on an output, and their contribution

Add an entry per person to the output's `group_authors` list. Each entry
is at least an `id`; `roles` (from the [CRediT taxonomy](https://credit.niso.org/))
and a free-text `detail` are optional, and work on any output type, not
just collaboration papers:

```yaml
authors:
  - "LIGO Scientific Collaboration and Virgo Collaboration and KAGRA Collaboration"
group_authors:
  - id: your-slug
    roles: [Software, "Formal analysis"]
    detail: "Ran the parameter estimation pipeline and wrote the population inference code."
  - id: another-slug
    roles: [Supervision]
```

The full set of CRediT roles (spelled exactly as below):
`Conceptualization`, `Data curation`, `Formal analysis`,
`Funding acquisition`, `Investigation`, `Methodology`,
`Project administration`, `Resources`, `Software`, `Supervision`,
`Validation`, `Visualization`, `Writing - original draft`,
`Writing - review & editing`.

`scripts/add_output.py publication --group-authors id1,id2` tags group
authors at the same time you scaffold a collaboration paper, but only
writes bare `{id: ...}` entries &mdash; add `roles`/`detail` by hand
afterwards, since contribution isn't something a lookup can guess.

Every `id` in `group_authors` must match an existing `data/people/<id>.yaml`
&mdash; `scripts/validate_outputs.py` checks this and CI will reject a typo
or a person who isn't in the roster yet.

## Auto-detecting group authors

```bash
python scripts/detect_group_authors.py            # report only
python scripts/detect_group_authors.py --write    # add confirmed matches
python scripts/detect_group_authors.py --only gw150914-discovery
```

Authors are taken from the full author list of each output's INSPIRE-HEP or
NASA ADS record (even where `authors` is collapsed to a collaboration
name), from DataCite or Crossref for outputs known only by DOI, and from
GitHub logins in a software output's `authors`.

| Match | Based on | Added by `--write` |
|---|---|---|
| Confirmed | ORCID, INSPIRE BAI, the author's linked INSPIRE profile, or GitHub login | Yes |
| Unconfirmed | Name only | No &mdash; check and add by hand |

A name match is dropped if the author's identifiers show it is someone
else, and only outputs dated within a person's membership (plus a year
after leaving) count (with no `joined` date, there is no earliest date). So for the best results, give everyone an `orcid` in
`data/people/`, `links.github` if they write software, and accurate
`joined`/`left` dates. The report suggests ORCIDs for people who lack one.

INSPIRE sometimes splits one person's papers between several author
profiles, only one of which has their ORCID. List the others so that both
tagging and discovery include them (the report suggests candidates):

```yaml
links:
  inspire: [J.Smith.3, J.Smith.7]
```

Better still, ask INSPIRE to merge the profiles.

The weekly workflow runs this with `--write`, so new tags arrive in its
pull request. CRediT `roles` and `detail` are still added by hand. Existing
entries are never changed, but a removed confirmed match will be added
again on the next run.

To check a new publication while scaffolding it (suggestions only):

```bash
python scripts/add_output.py publication --inspire 1421100 --detect-group-authors
```

## Validate locally (optional but recommended)

```bash
pip install -r requirements.txt
python scripts/validate_people.py
```

## Open a pull request

A GitHub Action schema-validates your file automatically. Once merged, the
person appears on the site's `/people/` page immediately (no fetcher
involved &mdash; people have no external metrics).
