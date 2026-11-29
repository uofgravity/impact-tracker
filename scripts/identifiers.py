"""Normalised identifier "keys" such as `doi:10.1000/x` or `arxiv:2301.00000`,
used to tell whether two records (from different services, or one already in
data/outputs/) describe the same output."""
import html
import re
import unicodedata

ARXIV_DOI_PREFIX = "10.48550/arxiv."


def norm_doi(value):
    value = (value or "").strip().lower()
    return re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", value)


def norm_arxiv(value):
    value = (value or "").strip().lower()
    value = re.sub(r"^(https?://(www\.)?arxiv\.org/(abs|pdf)/|arxiv:)", "", value)
    return re.sub(r"(v\d+)?(\.pdf)?$", "", value)


def norm_repo(url):
    """'github.com/owner/repo' from any URL pointing into a GitHub or GitLab
    repository, or None for anything else."""
    match = re.search(r"(github\.com|gitlab\.com|git\.ligo\.org)[/:]([\w.-]+)/([\w.-]+)", url or "", re.IGNORECASE)
    if not match:
        return None
    host, owner, repo = match.groups()
    return f"{host}/{owner}/{re.sub(r'[.]git$', '', repo)}".lower()


def doi_keys(value):
    """An arXiv DOI identifies the same thing as the bare arXiv id."""
    doi = norm_doi(value)
    if not doi:
        return set()
    if doi.startswith(ARXIV_DOI_PREFIX):
        return {f"arxiv:{norm_arxiv(doi[len(ARXIV_DOI_PREFIX):])}"}
    return {f"doi:{doi}"}


def arxiv_keys(value):
    arxiv = norm_arxiv(value)
    return {f"arxiv:{arxiv}"} if arxiv else set()


def parse_key(text):
    """Keys for a hand-written entry such as 'doi:10.1/x', 'inspire:123' or a
    repository URL. Empty if it isn't recognised."""
    text = str(text).strip()
    prefix, _, value = text.partition(":")
    prefix = prefix.lower()
    if prefix == "doi" or text.lower().startswith(("10.", "https://doi.org/")):
        return doi_keys(text)
    if prefix == "arxiv" or "arxiv.org/" in text.lower():
        return arxiv_keys(text)
    if prefix in ("inspire", "ads") and value.strip():
        return {f"{prefix}:{value.strip()}"}
    repo = norm_repo(value if prefix == "repo" else text)
    return {f"repo:{repo}"} if repo else set()


def record_keys(record):
    """Every identifier key for a data/outputs/*.yaml style record."""
    links = record.get("links") or {}
    keys = set()
    for field in ("doi", "zenodo"):
        keys |= doi_keys(links.get(field))
    keys |= arxiv_keys((record.get("publication") or {}).get("arxiv"))
    homepage = links.get("homepage") or ""
    if "arxiv.org/" in homepage:
        keys |= arxiv_keys(homepage)
    for field in ("inspire", "ads"):
        if links.get(field):
            keys.add(f"{field}:{str(links[field]).strip()}")
    repo = norm_repo(links.get("repo"))
    if repo and record.get("type") == "software":
        keys.add(f"repo:{repo}")
    return keys


def clean_text(text):
    """Plain text from a title or abstract that may carry HTML/MathML."""
    text = html.unescape(text or "")
    text = re.sub(r"</?[a-zA-Z][^<>]*>", "", text)
    return re.sub(r"\s+", " ", text).strip()


def title_key(output_type, title):
    """Titles only identify an output within a type: a data release is often
    named exactly like the paper it accompanies."""
    text = unicodedata.normalize("NFKD", clean_text(title)).lower()
    text = "".join(c for c in text if c.isalnum())
    return f"title:{output_type}:{text}" if len(text) > 3 else None
